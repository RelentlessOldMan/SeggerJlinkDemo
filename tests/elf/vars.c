/* Test program for cmmrun's HLL (Var.*) support. Only its debug info and initial data matter:
 * everything is linked into RAM, so loading the ELF puts each variable's initial value in place
 * and the simulator (which cannot execute) can read it. Built by tools/build_test_elf.py. */
#include <stdint.h>

typedef struct {
    uint8_t a;
    uint16_t b;
    uint32_t c;
    int8_t d;
} small_t;

typedef enum { RED = 1, GREEN = 2, BLUE = 7 } color_t;

struct node {
    int value;
    struct node *next;
    char name[8];
};

union word {
    uint32_t u32;
    uint8_t bytes[4];
};

int g_int = -5;
unsigned int g_uint = 0xDEADBEEF;
uint8_t g_u8 = 200;
int8_t g_s8 = -100;
int16_t g_s16 = -300;
uint16_t g_u16 = 0xBEEF;
int64_t g_s64 = -2;
uint64_t g_u64 = 0x1122334455667788ULL;
float g_float = 1.5f;
double g_double = -2.25;
char g_char = 'A';
_Bool g_bool = 1;
char g_str[16] = "hello";
const char *g_pstr = "world";
small_t g_small = {1, 2, 3, -4};
color_t g_color = BLUE;
int g_arr[4] = {10, 20, 30, 40};
uint8_t g_matrix[2][3] = {{1, 2, 3}, {4, 5, 6}};
struct node g_n2 = {2, 0, "two"};
struct node g_n1 = {1, &g_n2, "one"};
struct node *g_head = &g_n1;
small_t g_smalls[2] = {{5, 6, 7, 8}, {9, 10, 11, -12}};
union word g_word = {0x04030201};
struct {
    unsigned x : 3;
    unsigned y : 5;
    unsigned z : 12;
} g_bits = {5, 17, 1000};
volatile uint32_t g_zero;           /* .bss */
static int s_file = 9;              /* file-local */
int *g_pint = &g_arr[1];
void (*g_fp)(void);

int main(void)
{
    static int s_func = 3;          /* function-local static */
    g_zero = (uint32_t)(g_int + s_file + s_func);
    return 0;
}

void Reset_Handler(void)
{
    main();
    for (;;) {
    }
}
