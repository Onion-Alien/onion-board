// Leaves a crash dump when Windows ends a test worker for a damaged heap (0xC0000374).
// Windows' own crash dumps (WER LocalDumps) leave out that one: the worker just goes.
// Loaded by tests/conftest.py where OB_CRASH_DUMPS names the folder (CI's test jobs);
// OB_FULL_DUMPS names one for a second dump with all of the worker's memory.
//
//   g++ -O2 -shared -static -o heapdump.dll tests/native/heapdump.cpp -ldbghelp
#include <windows.h>
#include <dbghelp.h>

#include <cstdio>
#include <cwchar>

#ifndef STATUS_HEAP_CORRUPTION
#define STATUS_HEAP_CORRUPTION ((DWORD)0xC0000374)
#endif

// A process that dumps itself holds its other threads still while it asks its heap for
// memory: it hung in 11 of 600 tries. And with a damaged heap it can't be sure to start another
// (1 of 6 failed). So each worker has a helper from the start, a rundll32 with this DLL: it
// sleeps till the worker crashes or ends, and ends with it.
struct Crash {
    DWORD thread;
    EXCEPTION_POINTERS *info;
};
static Crash g_crash;            // (read by the helper)
static LONG g_by = 0;            // the thread that's being written about
static HANDLE g_crashed = nullptr, g_helper = nullptr;

static void event_name(wchar_t *name, DWORD pid) {
    wsprintfW(name, L"Local\\ob-heapdump-%lu", pid);
}

static void write_dump(HANDLE worker, DWORD pid, const char *variable, MINIDUMP_TYPE type,
                       MINIDUMP_EXCEPTION_INFORMATION *why) {
    char folder[MAX_PATH], path[MAX_PATH + 32];
    DWORD n = GetEnvironmentVariableA(variable, folder, MAX_PATH);
    if (!n || n >= MAX_PATH) return;
    snprintf(path, sizeof path, "%s\\heap-%lu.dmp", folder, pid);
    HANDLE file = CreateFileA(path, GENERIC_WRITE, 0, nullptr, CREATE_ALWAYS, 0, nullptr);
    if (file == INVALID_HANDLE_VALUE) return;
    MiniDumpWriteDump(worker, pid, file, type, why, nullptr, nullptr);
    CloseHandle(file);
}

extern "C" __declspec(dllexport) void CALLBACK Dump(HWND, HINSTANCE, LPSTR args, int) {
    unsigned long pid = 0;
    unsigned long long at = 0;
    wchar_t name[64];
    if (sscanf(args, "%lu %llu", &pid, &at) != 2) return;
    event_name(name, pid);
    HANDLE worker = OpenProcess(PROCESS_ALL_ACCESS, FALSE, pid);
    HANDLE crashed = OpenEventW(SYNCHRONIZE, FALSE, name);
    if (!worker || !crashed) return;
    HANDLE either[] = {crashed, worker};
    Crash crash{};
    if (WaitForMultipleObjects(2, either, FALSE, INFINITE) != WAIT_OBJECT_0 ||
        !ReadProcessMemory(worker, (void *)at, &crash, sizeof crash, nullptr))
        return;
    MINIDUMP_EXCEPTION_INFORMATION why{crash.thread, crash.info, TRUE};
    // with the memory the stacks point to: the damaged block is in there
    write_dump(worker, pid, "OB_CRASH_DUMPS", MiniDumpWithIndirectlyReferencedMemory, &why);
    // all of it, for heaprecord.py: read on the runner and deleted, never uploaded
    write_dump(worker, pid, "OB_FULL_DUMPS",
               (MINIDUMP_TYPE)(MiniDumpWithFullMemory | MiniDumpWithThreadInfo |
                               MiniDumpIgnoreInaccessibleMemory), &why);
}

static LONG CALLBACK on_exception(EXCEPTION_POINTERS *info) {
    if (info->ExceptionRecord->ExceptionCode != STATUS_HEAP_CORRUPTION)
        return EXCEPTION_CONTINUE_SEARCH;
    LONG me = (LONG)GetCurrentThreadId(), by = InterlockedCompareExchange(&g_by, me, 0);
    if (by == me) return EXCEPTION_CONTINUE_SEARCH;
    if (by) Sleep(INFINITE);   // another thread found it first, and its dump ends us all
    g_crash = {(DWORD)me, info};
    SetEvent(g_crashed);
    WaitForSingleObject(g_helper, 90000);   // (it ends once it's written)
    return EXCEPTION_CONTINUE_SEARCH;
}

static void start_helper(HINSTANCE self) {
    wchar_t me[MAX_PATH], name[64], line[MAX_PATH + 100];
    GetModuleFileNameW(self, me, MAX_PATH);
    event_name(name, GetCurrentProcessId());
    g_crashed = CreateEventW(nullptr, TRUE, FALSE, name);
    swprintf(line, MAX_PATH + 100, L"rundll32.exe \"%ls\",Dump %lu %llu", me,
             GetCurrentProcessId(), (unsigned long long)&g_crash);
    STARTUPINFOW start{};
    start.cb = sizeof start;
    PROCESS_INFORMATION it{};
    if (!CreateProcessW(nullptr, line, nullptr, nullptr, FALSE, CREATE_NO_WINDOW, nullptr, nullptr,
                        &start, &it))
        return;
    CloseHandle(it.hThread);
    g_helper = it.hProcess;
    AddVectoredExceptionHandler(1, on_exception);
}

BOOL WINAPI DllMain(HINSTANCE self, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH && GetEnvironmentVariableW(L"OB_CRASH_DUMPS", nullptr, 0)) {
        wchar_t program[MAX_PATH];
        GetModuleFileNameW(nullptr, program, MAX_PATH);
        if (!wcsstr(_wcslwr(program), L"rundll32")) start_helper(self);   // (the helper needs none)
    }
    return TRUE;
}
