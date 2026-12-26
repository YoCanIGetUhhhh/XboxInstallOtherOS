/* As pgo_runner.c, with a report when it crashes: which exception, where, the registers, and the addresses on the stack
   that are inside qemu.dll (native/pgo/crash_names.py finds the functions). */
#include <windows.h>
#include <stdio.h>

typedef int (*qemu_main_fn)(const char *, int, char **);
static HMODULE dll;
static unsigned long long base, size;

static void show(const char *what, unsigned long long a)
{
    if (a >= base && a < base + size) printf("%s qemu.dll+0x%llx\n", what, a - base); else printf("%s 0x%llx\n", what, a);
}

static LONG WINAPI last(EXCEPTION_POINTERS *p)
{
    static volatile LONG once;
    CONTEXT *c = p->ContextRecord; EXCEPTION_RECORD *r = p->ExceptionRecord; DWORD code = r->ExceptionCode;
    if (code < 0x80000000 || code == 0xe06d7363 || code == 0x406d1388 || code == 0x40010006) return EXCEPTION_CONTINUE_SEARCH;
    if (InterlockedIncrement(&once) > 1) return EXCEPTION_CONTINUE_SEARCH;
    MEMORY_BASIC_INFORMATION m; unsigned long long *s = (void *)c->Rsp;
    printf("CRASH exception 0x%08lx, thread %lu\n", code, GetCurrentThreadId());
    show("at", (unsigned long long)r->ExceptionAddress);
    if (r->NumberParameters >= 2) printf("%s 0x%llx\n", r->ExceptionInformation[0] == 0 ? "read of" : r->ExceptionInformation[0] == 1 ? "write to" : "run of", (unsigned long long)r->ExceptionInformation[1]);
    printf("rax %llx rbx %llx rcx %llx rdx %llx\nrsi %llx rdi %llx rbp %llx rsp %llx\n", c->Rax, c->Rbx, c->Rcx, c->Rdx, c->Rsi, c->Rdi, c->Rbp, c->Rsp);
    printf("r8 %llx r9 %llx r10 %llx r11 %llx\nr12 %llx r13 %llx r14 %llx r15 %llx\n", c->R8, c->R9, c->R10, c->R11, c->R12, c->R13, c->R14, c->R15);
    if (VirtualQuery((void *)c->Rip, &m, sizeof m) && m.State == MEM_COMMIT && !(m.Protect & (PAGE_NOACCESS | PAGE_GUARD))) {
        unsigned char *q = (void *)(c->Rip - 48); printf("code"); for (int i = 0; i < 80; i++) printf("%s%02x", i == 48 ? " | " : " ", q[i]); printf("\n");
    }
    NT_TIB *t = (NT_TIB *)NtCurrentTeb(); printf("stack %p to %p\n", t->StackLimit, t->StackBase); fflush(stdout);
    if (VirtualQuery(s, &m, sizeof m) && m.State == MEM_COMMIT) {
        unsigned long long *e = (void *)((char *)m.BaseAddress + m.RegionSize); int n = 0;
        for (int i = 0; s + i < e && i < 6000 && n < 70; i++) if (s[i] >= base && s[i] < base + size) { printf("stack+%d ", i * 8); show("", s[i]); n++; }
    }
    fflush(stdout);
    return EXCEPTION_CONTINUE_SEARCH;
}

int main(int argc, char **argv)
{
    HMODULE h = LoadLibraryA(argv[1]);
    if (!h) { printf("could not load %s (error %lu)\n", argv[1], GetLastError()); return 3; }
    dll = h; base = (unsigned long long)h; size = ((IMAGE_NT_HEADERS *)((char *)h + ((IMAGE_DOS_HEADER *)h)->e_lfanew))->OptionalHeader.SizeOfImage;
    AddVectoredExceptionHandler(0, last);      /* the last one: only what nobody else has handled */
    qemu_main_fn f = (qemu_main_fn)GetProcAddress(h, "qemu_dll_main");
    DWORD t0 = GetTickCount(); int rc = f(argv[2], argc - 3, argv + 3);
    printf("qemu_dll_main returned %d after %.1f s\n", rc, (GetTickCount() - t0) / 1000.0); fflush(stdout);
    return rc;
}
