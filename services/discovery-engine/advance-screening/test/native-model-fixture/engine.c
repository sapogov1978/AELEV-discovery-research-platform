/* A native child lifecycle fixture, not a model or inference implementation. */
#include <signal.h>
#include <unistd.h>

static volatile sig_atomic_t stopped = 0;
static void stop(int signal_number) {
    (void)signal_number;
    stopped = 1;
}

int main(void) {
    signal(SIGTERM, stop);
    signal(SIGINT, stop);
    while (!stopped) {
        pause();
    }
    return 0;
}
