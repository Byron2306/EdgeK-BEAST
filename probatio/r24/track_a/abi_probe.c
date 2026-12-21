#include <stdio.h>
#include <stddef.h>
#include <stdint.h>
typedef unsigned char Byte;
typedef struct {
    int p[2],head,next[2],prev[2],value;
    Byte on,dirty,defined,def[32],id[32];
} Node;
int main(void) {
    printf("sizeof(int)=%zu sizeof(Node)=%zu offsetof(p)=%zu offsetof(value)=%zu offsetof(on)=%zu offsetof(dirty)=%zu offsetof(def)=%zu offsetof(id)=%zu\n",
           sizeof(int), sizeof(Node), offsetof(Node,p), offsetof(Node,value),
           offsetof(Node,on), offsetof(Node,dirty), offsetof(Node,def), offsetof(Node,id));
    return 0;
}
