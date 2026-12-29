// Leaves a crash dump when Windows ends a test worker for a damaged heap (0xC0000374).
// Windows' own crash dumps (WER LocalDumps) leave out that one: the worker just goes.
// Loaded by tests/conftest.py where OB_CRASH_DUMPS names the folder (CI's test jobs).
//
//   g++ -O2 -shared -static -o heapdump.dll tests/native/heapdump.cpp -ldbghelp
#include <windows.h>
#include <dbghelp.h>

#ifndef STATUS_HEAP_CORRUPTION
#define STATUS_HEAP_CORRUPTION ((DWORD)0xC0000374)
#endif

static wchar_t g_folder[MAX_PATH];
static LONG g_done = 0;

static LONG CALLBACK on_exception(EXCEPTION_POINTERS *info) {
    if (info->ExceptionRecord->ExceptionCode != STATUS_HEAP_CORRUPTION ||
        InterlockedExchange(&g_done, 1))
        return EXCEPTION_CONTINUE_SEARCH;
    // (nothing here may ask the damaged heap for memory)
    wchar_t path[MAX_PATH + 32];
    wsprintfW(path, L"%s\\heap-%lu.dmp", g_folder, GetCurrentProcessId());
    HANDLE file = CreateFileW(path, GENERIC_WRITE, 0, nullptr, CREATE_ALWAYS, 0, nullptr);
    if (file != INVALID_HANDLE_VALUE) {
        MINIDUMP_EXCEPTION_INFORMATION why{GetCurrentThreadId(), info, FALSE};
        // with the memory the stacks point to: the damaged block is in there
        MiniDumpWriteDump(GetCurrentProcess(), GetCurrentProcessId(), file,
                          MiniDumpWithIndirectlyReferencedMemory, &why, nullptr, nullptr);
        CloseHandle(file);
    }
    return EXCEPTION_CONTINUE_SEARCH;
}

BOOL WINAPI DllMain(HINSTANCE, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        DWORD n = GetEnvironmentVariableW(L"OB_CRASH_DUMPS", g_folder, MAX_PATH);
        if (n > 0 && n < MAX_PATH) AddVectoredExceptionHandler(1, on_exception);
    }
    return TRUE;
}
