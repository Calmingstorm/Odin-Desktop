/*
 * odin-media-supervisor: the macOS boundary around one untrusted media worker (FFmpeg).
 *
 * The engine starts this program for each FFmpeg or ffprobe run, in a new session, with the
 * media input as stdin (a read-only open of its own), the output file as stdout and the
 * diagnostics file as stderr. This program starts the worker as its only child:
 *   - with the limits set in the child alone: CPU seconds, the largest file it may write,
 *     no core files, and at most NOFILE descriptors; no other descriptor is passed on;
 *   - under Seatbelt (/usr/bin/sandbox-exec -p PROFILE), which the engine writes: deny by default,
 *     read and execute only the worker itself, no network, no other files, no new processes.
 * It then watches the worker from outside the sandbox and stops it (SIGKILL) when:
 *   - the engine's link (the descriptor named by --link) closes, because the engine stopped the run
 *     or exited;
 *   - its own wall deadline passes, whatever the engine is doing;
 *   - the worker's memory footprint goes over the limit (sampled every 2 ms). macOS refuses an
 *     address-space limit this small, so the footprint is the measure; a run whose lifetime peak
 *     went over the limit is also refused when it ends, so a peak between two samples still counts.
 * The worker stays unreaped until it has exited, so a signal from here can only reach it.
 *
 * Exit status: the worker's exit code; 128 + N when it ended by signal N or was stopped here (the
 * last line on stderr then names why); 125 when the run could not be set up (stderr says why).
 *
 * Usage: odin-media-supervisor --link FD --wall-ms MS --footprint-mib MIB --cpu SECONDS
 *          --fsize BYTES --nofile N --profile PROFILE -- /ABSOLUTE/PROGRAM [ARGUMENT...]
 */
#include <errno.h>
#include <fcntl.h>
#include <libproc.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <unistd.h>

#define SANDBOX_EXEC "/usr/bin/sandbox-exec"
enum { TIMER_WALL = 1, TIMER_SAMPLE = 2 };
static const int watched_signals[] = {SIGTERM, SIGINT, SIGHUP};
#define WATCHED_SIGNALS (sizeof watched_signals / sizeof *watched_signals)
/* After the process watch, registered on its own: the link, two timers and each signal. */
#define WATCH_EVENTS (3 + WATCHED_SIGNALS)

static int setup_failed(const char *what) {
    fprintf(stderr, "odin-media-supervisor: setup: %s: %s\n", what, strerror(errno));
    return 125;
}

static int usage(void) {
    fprintf(stderr, "odin-media-supervisor: setup: usage: --link FD --wall-ms MS --footprint-mib MIB "
                    "--cpu SECONDS --fsize BYTES --nofile N --profile PROFILE -- /PROGRAM [ARG...]\n");
    return 125;
}

static int number(const char *text, long long low, long long high, long long *out) {
    char *end = NULL;
    errno = 0;
    long long value = strtoll(text, &end, 10);
    if (errno || end == text || *end || value < low || value > high) return -1;
    *out = value;
    return 0;
}

/* The worker's footprint now and its lifetime peak. A failed read is not a small footprint:
 * the caller treats it as lost supervision. An exited worker is still readable until it is
 * reaped, and this program reaps it only after its last read. */
static int footprint(pid_t pid, uint64_t *now, uint64_t *peak) {
    struct rusage_info_v4 info;
    if (proc_pid_rusage(pid, RUSAGE_INFO_V4, (rusage_info_t *)&info) != 0) return -1;
    if (now) *now = info.ri_phys_footprint;
    *peak = info.ri_lifetime_max_phys_footprint;
    return 0;
}

int main(int argc, char **argv) {
    long long link = -1, wall_ms = -1, footprint_mib = -1, cpu = -1, fsize = -1, nofile = -1;
    const char *profile = NULL;
    int index = 1, separated = 0;
    while (index < argc) {
        const char *flag = argv[index];
        if (!strcmp(flag, "--")) {
            separated = 1;
            index++;
            break;
        }
        if (index + 1 >= argc) return usage();
        const char *value = argv[index + 1];
        int bad = 0;
        if (!strcmp(flag, "--link")) bad = number(value, 3, 1023, &link);
        else if (!strcmp(flag, "--wall-ms")) bad = number(value, 1, 3600000, &wall_ms);
        else if (!strcmp(flag, "--footprint-mib")) bad = number(value, 16, 65536, &footprint_mib);
        else if (!strcmp(flag, "--cpu")) bad = number(value, 1, 3600, &cpu);
        else if (!strcmp(flag, "--fsize")) bad = number(value, 4096, (long long)1 << 40, &fsize);
        else if (!strcmp(flag, "--nofile")) bad = number(value, 8, 1024, &nofile);
        else if (!strcmp(flag, "--profile")) profile = value;
        else return usage();
        if (bad) return usage();
        index += 2;
    }
    if (!separated || index >= argc || argv[index][0] != '/' || link < 0 || wall_ms < 0
        || footprint_mib < 0 || cpu < 0 || fsize < 0 || nofile < 0 || !profile || !*profile)
        return usage();
    if (fcntl((int)link, F_SETFD, FD_CLOEXEC) == -1) return setup_failed("link descriptor");

    /* Signals reach this program only through the queue; the worker starts with defaults. */
    sigset_t blocked, none;
    sigemptyset(&blocked);
    sigemptyset(&none);
    for (size_t i = 0; i < sizeof watched_signals / sizeof *watched_signals; i++)
        sigaddset(&blocked, watched_signals[i]);
    sigprocmask(SIG_BLOCK, &blocked, NULL);
    signal(SIGPIPE, SIG_IGN);

    size_t extra = (size_t)(argc - index);
    char **worker_argv = calloc(extra + 4, sizeof *worker_argv);
    if (!worker_argv) return setup_failed("memory");
    worker_argv[0] = "sandbox-exec";
    worker_argv[1] = "-p";
    worker_argv[2] = (char *)profile;
    for (size_t i = 0; i < extra; i++) worker_argv[3 + i] = argv[index + (int)i];

    pid_t worker = fork();
    if (worker == -1) return setup_failed("fork");
    if (worker == 0) {
        /* The child: limits that only the worker carries, then the sandbox. */
        struct rlimit limit;
        limit.rlim_cur = limit.rlim_max = (rlim_t)cpu;
        if (setrlimit(RLIMIT_CPU, &limit)) _exit(setup_failed("cpu limit"));
        limit.rlim_cur = limit.rlim_max = (rlim_t)fsize;
        if (setrlimit(RLIMIT_FSIZE, &limit)) _exit(setup_failed("file size limit"));
        limit.rlim_cur = limit.rlim_max = 0;
        if (setrlimit(RLIMIT_CORE, &limit)) _exit(setup_failed("core limit"));
        for (int fd = 3; fd < (int)nofile || fd < 256; fd++) close(fd);
        limit.rlim_cur = limit.rlim_max = (rlim_t)nofile;
        if (setrlimit(RLIMIT_NOFILE, &limit)) _exit(setup_failed("descriptor limit"));
        signal(SIGPIPE, SIG_DFL);
        sigprocmask(SIG_SETMASK, &none, NULL);
        char *empty_environment[] = {NULL};
        execve(SANDBOX_EXEC, worker_argv, empty_environment);
        _exit(setup_failed("start " SANDBOX_EXEC));
    }

    const char *reason = NULL, *lost = NULL;
    int exited = 0;
    uint64_t limit_bytes = (uint64_t)footprint_mib << 20;
    int queue = kqueue();
    if (queue == -1) {
        lost = "supervision unavailable";
    } else {
        struct kevent process;
        EV_SET(&process, worker, EVFILT_PROC, EV_ADD, NOTE_EXIT, 0, NULL);
        if (kevent(queue, &process, 1, NULL, 0, NULL) == -1) {
            /* A worker that has already exited is collected below; nothing else is watched. */
            if (errno == ESRCH) exited = 1;
            else lost = "supervision unavailable";
        }
    }
    if (!lost && !exited) {
        struct kevent changes[WATCH_EVENTS];
        size_t count = 0;
        EV_SET(&changes[count++], (int)link, EVFILT_READ, EV_ADD, 0, 0, NULL);
        EV_SET(&changes[count++], TIMER_WALL, EVFILT_TIMER, EV_ADD | EV_ONESHOT, 0, wall_ms, NULL);
        EV_SET(&changes[count++], TIMER_SAMPLE, EVFILT_TIMER, EV_ADD, NOTE_USECONDS, 2000, NULL);
        for (size_t i = 0; i < WATCHED_SIGNALS && count < WATCH_EVENTS; i++)
            EV_SET(&changes[count++], watched_signals[i], EVFILT_SIGNAL, EV_ADD, 0, 0, NULL);
        if (count != WATCH_EVENTS || kevent(queue, changes, (int)count, NULL, 0, NULL) == -1)
            lost = "supervision unavailable";
    }

    while (!lost && !reason && !exited) {
        struct kevent event;
        int got = kevent(queue, NULL, 0, &event, 1, NULL);
        if (got == -1) {
            if (errno == EINTR) continue;
            lost = "supervision failed";
            break;
        }
        if (event.filter == EVFILT_PROC) break;
        if (event.filter == EVFILT_READ) {
            char buffer[64];
            ssize_t read_bytes = read((int)link, buffer, sizeof buffer);
            if (read_bytes == 0 || (read_bytes < 0 && errno != EAGAIN && errno != EINTR))
                reason = "the engine closed its link";
        } else if (event.filter == EVFILT_TIMER && event.ident == TIMER_WALL) {
            reason = "wall time limit";
        } else if (event.filter == EVFILT_TIMER && event.ident == TIMER_SAMPLE) {
            uint64_t now = 0, peak = 0;
            if (footprint(worker, &now, &peak) != 0) lost = "memory accounting unavailable";
            else if (now > limit_bytes || peak > limit_bytes) reason = "memory limit";
        } else if (event.filter == EVFILT_SIGNAL) {
            reason = "stop requested";
        }
    }
    /* Without the watch there is no boundary: never leave the worker running. */
    if (reason || lost) kill(worker, SIGKILL);

    /* Read the lifetime peak before reaping: a zombie still answers proc_pid_rusage. */
    int status = 0;
    siginfo_t info;
    while (waitid(P_PID, (id_t)worker, &info, WEXITED | WNOWAIT) == -1 && errno == EINTR) {
    }
    uint64_t peak = 0;
    if (footprint(worker, NULL, &peak) != 0) {
        if (!lost) lost = "memory accounting unavailable";
    } else if (!reason && !lost && peak > limit_bytes) {
        reason = "memory limit";
    }
    while (waitpid(worker, &status, 0) == -1) {
        if (errno != EINTR) return setup_failed("waitpid");
    }
    if (lost) {
        fprintf(stderr, "odin-media-supervisor: setup: %s\n", lost);
        return 125;
    }
    if (reason) {
        if (!strcmp(reason, "memory limit"))
            fprintf(stderr, "odin-media-supervisor: stopped: memory limit (peak %llu MiB)\n",
                    (unsigned long long)(peak >> 20));
        else
            fprintf(stderr, "odin-media-supervisor: stopped: %s\n", reason);
        return 128 + SIGKILL;
    }
    if (WIFEXITED(status)) return WEXITSTATUS(status);
    if (WIFSIGNALED(status)) {
        fprintf(stderr, "odin-media-supervisor: stopped: signal %d\n", WTERMSIG(status));
        return 128 + WTERMSIG(status);
    }
    return 125;
}
