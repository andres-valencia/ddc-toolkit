// Starts the agent's Python as a child, so this signed app is the process
// macOS holds responsible for Local Network and Input Monitoring. Expects the
// agent in ~/r45w-agent; see agent/README.md for how to build it.
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;
static pid_t child = 0;
static void forward(int sig) { if (child > 0) kill(child, sig); }

int main(void) {
    const char *home = getenv("HOME");
    char python[1024], script[1024];
    if (!home) { fprintf(stderr, "HOME is not set\n"); return 1; }
    snprintf(python, sizeof python, "%s/r45w-agent/.venv/bin/python", home);
    snprintf(script, sizeof script, "%s/r45w-agent/r45w-agent.py", home);
    char *argv[] = {python, "-I", script, "run", NULL};

    signal(SIGTERM, forward); signal(SIGINT, forward); signal(SIGHUP, forward);
    if (posix_spawn(&child, python, NULL, NULL, argv, environ) != 0) { perror("posix_spawn"); return 1; }
    int status;
    while (waitpid(child, &status, 0) < 0) {}
    return WIFEXITED(status) ? WEXITSTATUS(status) : 1;
}
