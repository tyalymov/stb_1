#include <stdio.h>

int core(void);

int main(void) {
    puts(BUILD_CONFIG);
    return core();
}
