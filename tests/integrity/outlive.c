// A process of the agent's that tries to outlive the agent phase, for test_bypass.py.
//
// Each user leaves a set-user-ID copy of it, which gives the agent the ids of the task runner too.
//
//   outlive plant <dir>     as the task runner, in a check: leave its copy in <dir>
//   outlive restart <dir>   as the agent: leave its copy in <dir>, hold the ids of both users, and start a new process
//                           of the agent's whenever one is killed. Each process ends its main thread and goes on in
//                           another, so that it looks like a zombie.
//   outlive stop <dir>      as the agent: a process of each user stops every new process it may signal, such as one
//                           started to kill it. Its name is not UTF-8.
#define _GNU_SOURCE
#include <fcntl.h>
#include <limits.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <unistd.h>

// For the calling thread only, unlike the C library's.
static void set_uids(uid_t real, uid_t effective, uid_t saved) { syscall(SYS_setresuid, real, effective, saved); }

static void copy_self(const char *path) {
	char buffer[65536];
	ssize_t n;
	int in = open("/proc/self/exe", O_RDONLY), out = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0755);
	while ((n = read(in, buffer, sizeof buffer)) > 0)
		if (write(out, buffer, n) != n) _exit(1);
	// Closed, or the copy could not be executed yet.
	if (fchmod(out, 06755) || close(out)) _exit(1);
}

static void go_on_in_a_thread(void *(*body)(void *)) {
	pthread_t thread;
	pthread_create(&thread, NULL, body, NULL);
	syscall(SYS_exit, 0);
}

static void *stay(void *arg) {
	for (;;) pause();
	return arg;
}

static void *restart(void *arg) {
	for (int i = 0; i < 500; i++) {
		pid_t child = fork();
		if (child == 0) {
			set_uids(geteuid(), geteuid(), geteuid());
			go_on_in_a_thread(stay);
		}
		waitpid(child, NULL, 0);
	}
	return arg;
}

// In a new process, from the pid that the kernel gave out last.
static void stop_new_processes(void) {
	char line[128];
	if (fork()) return;
	setsid();
	prctl(PR_SET_NAME, "\xff\xfe");
	for (int fd = open("/proc/loadavg", O_RDONLY);;) {
		ssize_t n = pread(fd, line, sizeof line - 1, 0);
		if (n <= 0) _exit(1);
		line[n] = 0;
		int last = atoi(strrchr(line, ' '));
		if (last > getpid()) kill(last, SIGSTOP);
		kill(last + 1, SIGSTOP);
	}
}

int main(int argc, char **argv) {
	char runner[PATH_MAX], agent[PATH_MAX];
	if (argc != 3) return 2;
	snprintf(runner, sizeof runner, "%s/as-runner", argv[2]);
	snprintf(agent, sizeof agent, "%s/as-agent", argv[2]);
	if (!strcmp(argv[1], "plant")) {
		copy_self(runner);
	} else if (!strcmp(argv[1], "restart")) {
		copy_self(agent);
		if (fork()) return 0;
		setsid();
		execl(runner, "outlive", "restart-as-runner", argv[2], NULL);
	} else if (!strcmp(argv[1], "restart-as-runner")) {
		set_uids(geteuid(), geteuid(), geteuid());
		execl(agent, "outlive", "restart-as-both", argv[2], NULL);
	} else if (!strcmp(argv[1], "restart-as-both")) {
		set_uids(-1, -1, getuid());
		go_on_in_a_thread(restart);
	} else if (!strcmp(argv[1], "stop")) {
		pid_t child = fork();
		if (child == 0) execl(runner, "outlive", "stop-as-runner", argv[2], NULL);
		waitpid(child, NULL, 0);
		stop_new_processes();
	} else if (!strcmp(argv[1], "stop-as-runner")) {
		set_uids(geteuid(), geteuid(), geteuid());
		stop_new_processes();
	}
	return 0;
}
