/* Runs qemu.dll on the build machine, the same way the app does (qemu_dll_main), for the PGO training run and
   for the speed comparison. Usage: pgo_runner <path to qemu.dll> <output text file> qemu-system-x86_64 <args...> */
#include <windows.h>
#include <stdio.h>

typedef int (*qemu_main_fn)(const char *, int, char **);

int main(int argc, char **argv)
{
    if (argc < 4) { printf("usage: pgo_runner qemu.dll out.txt qemu-system-x86_64 args...\n"); return 2; }
    HMODULE h = LoadLibraryA(argv[1]);
    if (!h) { printf("could not load %s (error %lu)\n", argv[1], GetLastError()); return 3; }
    qemu_main_fn f = (qemu_main_fn)GetProcAddress(h, "qemu_dll_main");
    if (!f) { printf("qemu_dll_main not found\n"); return 4; }
    DWORD t0 = GetTickCount();
    int rc = f(argv[2], argc - 3, argv + 3);
    printf("qemu_dll_main returned %d after %.1f s\n", rc, (GetTickCount() - t0) / 1000.0);
    fflush(stdout);
    return rc;   /* normal process exit: the PGO training DLL writes its profile files now */
}
