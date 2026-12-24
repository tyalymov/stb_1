#include "common.hpp"

int a();
int b();
int c();

int main() { return a() + b() + c() == scaled(97 + 98 + 99) ? 0 : 1; }
