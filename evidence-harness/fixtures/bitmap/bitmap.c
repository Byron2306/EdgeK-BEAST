#define _POSIX_C_SOURCE 200809L
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <immintrin.h>
#include <inttypes.h>
static uint64_t rng=123456789; static uint64_t rnd(void){rng^=rng<<13;rng^=rng>>7;rng^=rng<<17;return rng;}
static uint64_t ns(void){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;}
static void *alloc(size_t n){void *p=calloc(1,n);if(!p){perror("calloc");exit(2);}return p;}
/* Six predicates: required, resident, verified, compatible, authorized, revoked. */
__attribute__((noinline,optimize("no-tree-vectorize"))) static void records(const uint8_t *r,uint64_t *o,size_t n){for(size_t i=0;i<n;i+=64){uint64_t w=0;for(unsigned j=0;j<64;j++)w|=(uint64_t)((r[i+j]&63)==31)<<j;o[i/64]=w;}}
__attribute__((noinline,optimize("no-tree-vectorize"))) static void scalar(uint64_t **b,uint64_t *o,size_t w){for(size_t i=0;i<w;i++)o[i]=b[0][i]&b[1][i]&b[2][i]&b[3][i]&b[4][i]&~b[5][i];}
__attribute__((noinline,target("avx2"))) static void simd(uint64_t **b,uint64_t *o,size_t w){for(size_t i=0;i<w;i+=4){__m256i x=_mm256_loadu_si256((void*)(b[0]+i));for(int k=1;k<5;k++)x=_mm256_and_si256(x,_mm256_loadu_si256((void*)(b[k]+i)));x=_mm256_andnot_si256(_mm256_loadu_si256((void*)(b[5]+i)),x);_mm256_storeu_si256((void*)(o+i),x);}}
__attribute__((noinline)) static void auto_records(const uint8_t *r,uint64_t *o,size_t n){for(size_t i=0;i<n;i+=64){uint64_t w=0;for(unsigned j=0;j<64;j++)w|=(uint64_t)((r[i+j]&63)==31)<<j;o[i/64]=w;}}
static void set(uint8_t *r,uint64_t **b,size_t i,uint8_t v){r[i]=v;for(int k=0;k<6;k++){uint64_t m=UINT64_C(1)<<(i%64);b[k][i/64]=(b[k][i/64]&~m)|((v&(1<<k))?m:0);}}
int main(int argc,char **argv){size_t max=argc>1?strtoull(argv[1],0,10):16777216;int avx=__builtin_cpu_supports("avx2");fprintf(stderr,"AVX2=%d\n",!!avx);puts("positions,density,rep,lane,query_ns,build_ns,mutation_ns,mutations,selected,input_bytes");size_t sizes[]={1024,65536,1048576,16777216};for(int s=0;s<4;s++){size_t n=sizes[s],w=n/64;if(n>max)continue;uint8_t *r=alloc(n);uint64_t *b[6],*ref=alloc(w*8),*out=alloc(w*8);for(int k=0;k<6;k++)b[k]=alloc(w*8);for(int d=0;d<3;d++){int density=(int[]){1,50,99}[d];for(size_t i=0;i<n;i++){uint8_t v=0;for(int k=0;k<6;k++)if(rnd()%100<(unsigned)(k==5?100-density:density))v|=1<<k;r[i]=v;}uint64_t t=ns();for(size_t i=0;i<n;i++)set(r,b,i,r[i]);uint64_t build=ns()-t;for(int rep=0;rep<7;rep++){size_t changes=n/1000+1;t=ns();for(size_t j=0;j<changes;j++){size_t i=rnd()%n;set(r,b,i,r[i]^(1<<(rnd()%6)));}uint64_t mut=ns()-t;records(r,ref,n);uint64_t count=0;for(size_t i=0;i<w;i++)count+=__builtin_popcountll(ref[i]);int order[]={0,1,2,3};for(int j=3;j>0;j--){int k=rnd()%(j+1),a=order[j];order[j]=order[k];order[k]=a;}for(int j=0;j<4;j++){int l=order[j];if(l==3&&!avx)continue;memset(out,0,w*8);t=ns();if(l==0)records(r,out,n);if(l==1)auto_records(r,out,n);if(l==2)scalar(b,out,w);if(l==3)simd(b,out,w);uint64_t elapsed=ns()-t;if(memcmp(ref,out,w*8)){fprintf(stderr,"MISMATCH\n");return 1;}printf("%zu,%d,%d,%s,%"PRIu64",%"PRIu64",%"PRIu64",%zu,%"PRIu64",%zu\n",n,density,rep,(char*[]){"records_scalar","records_auto","bitmap_scalar","bitmap_avx2"}[l],elapsed,build,mut,changes,count,l<2?n:6*w*8);}}}for(int k=0;k<6;k++)free(b[k]);free(r);free(ref);free(out);}fprintf(stderr,"BITMAP_EXACT=PASS\n");return 0;}
