int leaf1(void);
int leaf2(void);
int leaf3(void);
int leaf4(void);
int leaf5(void);
int leaf6(void);
int leaf7(void);
int leaf8(void);

int main(void) {
    int sum = leaf1() + leaf2() + leaf3() + leaf4() + leaf5() + leaf6() + leaf7() + leaf8();
    return sum == 36 ? 0 : 1;
}
