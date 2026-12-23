### Fixed

- Mic set-up no longer reports that the mic driver has never run when the log was removed during a repair or reinstall while the ring file shows it previously ran.
- When Windows has Audio enhancements turned off for the mic, the set-up error and the Setup card now say so plainly and point to turning them back on or repairing instead of only saying the driver isn't running or to restart the PC.
- Mic diagnostics now check whether the ring file's timestamp actually moved during the open-mic check instead of treating an older block from the last two minutes as proof it loaded.
