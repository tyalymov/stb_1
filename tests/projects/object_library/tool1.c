int util(int value);
int log_level(void);

int main(void) { return util(log_level()) == 3 ? 0 : 1; }
