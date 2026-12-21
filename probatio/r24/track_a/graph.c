/* R19. Local trusted FFI supplies arrays of the documented lengths.
   One graph per branch. No persistent handles outside this process. */
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>
#include <time.h>
/* Use the Debian OpenSSL 3 ABI even on hosts without development headers. */
typedef struct evp_md_ctx_st EVP_MD_CTX;
typedef struct evp_md_st EVP_MD;
typedef struct engine_st ENGINE;
extern EVP_MD_CTX *EVP_MD_CTX_new(void);
extern void EVP_MD_CTX_free(EVP_MD_CTX *);
extern const EVP_MD *EVP_sha256(void);
extern int EVP_DigestInit_ex(EVP_MD_CTX *,const EVP_MD *,ENGINE *);
extern int EVP_DigestUpdate(EVP_MD_CTX *,const void *,size_t);
extern int EVP_DigestFinal_ex(EVP_MD_CTX *,unsigned char *,unsigned int *);
typedef unsigned char Byte;
typedef struct {
    int p[2],head,next[2],prev[2],value;
    Byte on,dirty,defined,def[32],id[32];
} Node;
typedef struct {
    int n,select,mode,inputs[3],failed;
    Byte table[512];
    EVP_MD_CTX *ctx;
    const EVP_MD *md;
    Node nodes[];
} Graph;
static int hash(Graph *g,const Byte *msg,size_t n,Byte *out){
    unsigned int size=0;
    return EVP_DigestInit_ex(g->ctx,g->md,NULL)==1 &&
           EVP_DigestUpdate(g->ctx,msg,n)==1 &&
           EVP_DigestFinal_ex(g->ctx,out,&size)==1 && size==32;
}
static void le(Byte *buf,uint32_t x){
    for(int j=0;j<4;j++)buf[j]=(Byte)(x>>(8*j));
}
static int identify(Graph *g,int i){
    static const Byte type[]="TRUTH3/NAND/v1";
    Node *q=&g->nodes[i];
    if(!q->defined || g->mode==0){
        Byte d[sizeof(type)+12];
        memcpy(d,type,sizeof(type));
        le(d+sizeof(type),i);
        le(d+sizeof(type)+4,q->p[0]);
        le(d+sizeof(type)+8,q->p[1]);
        if(!hash(g,d,sizeof(d),q->def))return 0;
        q->defined=1;
    }
    Byte raw[107]={0};
    memcpy(raw,"NXSTATE1",8);
    memcpy(raw+8,q->def,32);
    raw[40]=q->on; raw[41]=(q->value>=0); raw[42]=(q->value<0?0:q->value);
    if(i>=3)for(int k=0;k<2;k++)
        if(q->p[k]>=0)memcpy(raw+43+32*k,g->nodes[q->p[k]].id,32);
    return hash(g,raw,i<3?43:107,q->id);
}
/* Each port has its own reverse edge, even if both target the same node. */
static void edge(Graph *g,int i,int k,int attach){
    Node *q=g->nodes+i;
    if(!g->select || q->p[k]<0 || i<3)return;
    int *head=&g->nodes[q->p[k]].head;
    int a=q->prev[k],b=q->next[k],e=2*i+k;
    if(attach){
        q->prev[k]=-1; q->next[k]=*head;
        if(*head>=0)g->nodes[*head/2].prev[*head%2]=e;
        *head=e;
    }else{
        if(a<0)*head=b;else g->nodes[a/2].next[a%2]=b;
        if(b>=0)g->nodes[b/2].prev[b%2]=a;
    }
}
static int op(int mode,const Byte *t,int a,int b){
    return mode==2 ? t[(a&15)*16+(b&15)] | (t[256+(a>>4)*16+(b>>4)]<<4) : 255^(a&b);
}
int sweep(int mode,const Byte *table,Byte *out){
    if(mode<0 || mode>2 || !table || !out)return -1;
    for(int a=0;a<256;a++)for(int b=0;b<256;b++)out[a*256+b]=op(mode,table,a,b);
    return 0;
}
static void compute(Graph *g,int i){
    Node *q=g->nodes+i;int v=-1;
    if(q->on){
        if(i<3)v=g->inputs[i];
        else if(q->p[0]>=0 && q->p[1]>=0){
            int a=g->nodes[q->p[0]].value,b=g->nodes[q->p[1]].value;
            if(a>=0 && b>=0)v=op(g->mode,g->table,a,b);
        }
    }
    q->value=v;
}
void release_graph(Graph *g){
    if(g){EVP_MD_CTX_free(g->ctx);free(g);}
}
/* p: 2n, enabled: n, inputs: 3, table: 512 */
Graph *make_graph(int n,int sel,int mode,const int *p,const int *enabled,const int *inputs,const Byte *table){
    if(n<3 || n>1000000 || sel<0 || sel>1 || mode<0 || mode>2 || !p || !enabled || !inputs || !table)return NULL;
    Graph *g=calloc(1,sizeof(*g)+(size_t)n*sizeof(Node));
    if(!g)return NULL;
    g->ctx=EVP_MD_CTX_new();g->md=EVP_sha256();
    if(!g->ctx || !g->md)goto fail;
    g->n=n;g->select=sel;g->mode=mode;memcpy(g->table,table,512);
    for(int j=0;j<3;j++){
        if(inputs[j]<0 || inputs[j]>255)goto fail;
        g->inputs[j]=inputs[j];
    }
    for(int i=0;i<n;i++){
        Node *q=g->nodes+i;q->head=-1;
        if(enabled[i]<0 || enabled[i]>1)goto fail;
        q->on=enabled[i];
        for(int k=0;k<2;k++){
            int j=p[2*i+k];
            if(j>=i || (i>=3 && j < -1))goto fail;
            q->p[k]=j;edge(g,i,k,1);
        }
        compute(g,i);if(!identify(g,i))goto fail;
    }
    return g;
fail:release_graph(g);return NULL;
}
static uint64_t now(void){
    struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);
    return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;
}
/* edits: 4*m ints, optional timings: 3, optional dirty mask: n */
int apply_batch(Graph *g,int m,const int *edits,uint64_t *timings,Byte *mask){
    if(!g || g->failed || m<0 || m>1000000 || !edits)return -1;
    uint64_t start=timings?now():0;
    for(int j=0;j<m;j++){
        const int *e=edits+4*j;
        int k=e[0],i=e[1],a=e[2],b=e[3];
        if(i<0 || i>=g->n || k<0 || k>2)return -2;
        if((k==0 && (i>=3 || a<0 || a>255)) || (k==1 && (a<0 || a>1)) ||
           (k==2 && (i<3 || a < -1 || b < -1 || a>=i || b>=i)))return -3;
    }
    for(int j=0;j<m;j++){
        const int *e=edits+4*j;
        int k=e[0],i=e[1],a=e[2],b=e[3];
        Node *q=g->nodes+i;
        if(k==0){if(g->inputs[i]==a)continue;g->inputs[i]=a;}
        if(k==1){if(q->on==a)continue;q->on=a;}
        if(k==2){
            if(q->p[0]==a && q->p[1]==b)continue;
            for(int l=0;l<2;l++)edge(g,i,l,0);
            q->p[0]=a;q->p[1]=b;q->defined=0;
            for(int l=0;l<2;l++)edge(g,i,l,1);
        }
        q->dirty=1;
    }
    int total=0;
    for(int i=0;i<g->n;i++){
        Node *q=g->nodes+i;
        if(!g->select)q->dirty=1;
        if(q->dirty){
            total++;
            for(int e=q->head;e>=0;e=g->nodes[e/2].next[e%2])g->nodes[e/2].dirty=1;
        }
    }
    uint64_t a=timings?now():0;
    for(int i=0;i<g->n;i++)if(g->nodes[i].dirty)compute(g,i);
    uint64_t b=timings?now():0;
    for(int i=0;i<g->n;i++){
        Node *q=g->nodes+i;
        if(mask)mask[i]=q->dirty;
        if(q->dirty && !identify(g,i)){g->failed=1;return -4;}
        q->dirty=0;
    }
    if(timings){timings[0]=a-start;timings[1]=b-a;timings[2]=now()-b;}
    return total;
}
/* Exact compact JSON for NXSTATE1 snapshots. */
int snapshot_json(Graph *g,char *buf,size_t cap){
    if(!g || g->failed || !buf || cap<128+(size_t)g->n*112)return -1;
    static const char hex[]="0123456789abcdef";
    char *p=buf;
#define ADD(s) do { memcpy(p,s,sizeof(s)-1);p+=sizeof(s)-1; } while(0)
#define NUM(...) do {int z=snprintf(p,cap-(size_t)(p-buf),__VA_ARGS__);if(z<0 || (size_t)z>=cap-(size_t)(p-buf))return -2;p+=z;}while(0)
    ADD("{\"enabled\":[");
    for(int i=0;i<g->n;i++){
        if(i)*p++=',';
        if(g->nodes[i].on){ADD("true");}else{ADD("false");}
    }
    ADD("],\"ids\":[");
    for(int i=0;i<g->n;i++){
        if(i)*p++=',';
        *p++='"';
        for(int k=0;k<32;k++){
            unsigned v=g->nodes[i].id[k];*p++=hex[v>>4];*p++=hex[v&15];
        }
        *p++='"';
    }
    ADD("],\"inputs\":[");
    NUM("%d,%d,%d",g->inputs[0],g->inputs[1],g->inputs[2]);
    ADD("],\"parents\":[");
    for(int i=0;i<g->n;i++){
        if(i)*p++=',';
        NUM("[%d,%d]",g->nodes[i].p[0],g->nodes[i].p[1]);
    }
    ADD("],\"values\":[");
    for(int i=0;i<g->n;i++){
        if(i)*p++=',';
        if(g->nodes[i].value<0){ADD("null");}else{NUM("%d",g->nodes[i].value);}
    }
    ADD("]}");
    return (int)(p-buf);
}
