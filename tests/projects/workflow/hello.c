#include <time.h>

/* The test runs this program. It sleeps 0.2 s: CMake records times in whole
   milliseconds, and a test that runs in under one can start after the
   recorded end of ctest, so longpole drops it. */
int main(void)
{
    struct timespec pause = {0, 200000000};
    return nanosleep(&pause, 0);
}
