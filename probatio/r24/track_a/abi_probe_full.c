#include <stdio.h>
#include <stddef.h>
typedef unsigned char Byte;
typedef struct {
    int p[2],head,next[2],prev[2],value;
    Byte on,dirty,defined,def[32],id[32];
} Node;
typedef struct evp_md_ctx_st EVP_MD_CTX;
typedef struct evp_md_st EVP_MD;
typedef struct {
    int n,select,mode,inputs[3],failed;
    Byte table[512];
    EVP_MD_CTX *ctx;
    const EVP_MD *md;
    Node nodes[];
} Graph;
int main(void){
    printf("sizeof(int)=%zu sizeof(void*)=%zu sizeof(Node)=%zu alignof(Node)=%zu\n",sizeof(int),sizeof(void*),sizeof(Node),_Alignof(Node));
    printf("Node.p=%zu Node.head=%zu Node.next=%zu Node.prev=%zu Node.value=%zu\n",offsetof(Node,p),offsetof(Node,head),offsetof(Node,next),offsetof(Node,prev),offsetof(Node,value));
    printf("Node.on=%zu Node.dirty=%zu Node.defined=%zu Node.def=%zu Node.id=%zu\n",offsetof(Node,on),offsetof(Node,dirty),offsetof(Node,defined),offsetof(Node,def),offsetof(Node,id));
    printf("offsetof(Graph,nodes)=%zu offsetof(Graph,table)=%zu offsetof(Graph,failed)=%zu offsetof(Graph,ctx)=%zu\n",offsetof(Graph,nodes),offsetof(Graph,table),offsetof(Graph,failed),offsetof(Graph,ctx));
    return 0;
}
