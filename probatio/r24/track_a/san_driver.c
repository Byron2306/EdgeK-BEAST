/* ASan+UBSan driver: compiles together with graph.c. Deterministic PRNG. */
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>
typedef unsigned char Byte;
typedef struct G Graph;
extern Graph *make_graph(int,int,int,const int*,const int*,const int*,const Byte*);
extern int apply_batch(Graph*,int,const int*,uint64_t*,Byte*);
extern int snapshot_json(Graph*,char*,size_t);
extern void release_graph(Graph*);
extern int sweep(int,const Byte*,Byte*);
static uint64_t s=0x9E3779B97F4A7C15ULL;
static uint64_t rnd(void){s^=s<<13;s^=s>>7;s^=s<<17;return s;}
static int rr(int lo,int hi){return lo+(int)(rnd()%(uint64_t)(hi-lo+1));}
static Byte table[512];
static long refusals=0, checks=0, oracle_checks=0, transitions=0, topo=0;
#define FAIL(...) do{fprintf(stderr,"SAN_FAIL topo=%ld t=%ld: ",topo,transitions);fprintf(stderr,__VA_ARGS__);fprintf(stderr,"\n");exit(1);}while(0)
static int N,mode; static int P[2*4096],E[4096],IN[3];
static int vals[4096]; static Byte ids[4096][32];
/* independent oracle: recompute values + NXSTATE1 ids via a tiny SHA-256 */
typedef struct{uint32_t h[8];uint64_t len;Byte buf[64];size_t n;}SH;
static const uint32_t K[64]={0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2};
#define ROR(x,n) (((x)>>(n))|((x)<<(32-(n))))
static void blk(SH*c,const Byte*p){uint32_t w[64],a,b,cc,d,e,f,g,h;for(int i=0;i<16;i++)w[i]=(uint32_t)p[4*i]<<24|(uint32_t)p[4*i+1]<<16|(uint32_t)p[4*i+2]<<8|p[4*i+3];for(int i=16;i<64;i++){uint32_t s0=ROR(w[i-15],7)^ROR(w[i-15],18)^(w[i-15]>>3),s1=ROR(w[i-2],17)^ROR(w[i-2],19)^(w[i-2]>>10);w[i]=w[i-16]+s0+w[i-7]+s1;}a=c->h[0];b=c->h[1];cc=c->h[2];d=c->h[3];e=c->h[4];f=c->h[5];g=c->h[6];h=c->h[7];for(int i=0;i<64;i++){uint32_t S1=ROR(e,6)^ROR(e,11)^ROR(e,25),ch=(e&f)^(~e&g),t1=h+S1+ch+K[i]+w[i],S0=ROR(a,2)^ROR(a,13)^ROR(a,22),mj=(a&b)^(a&cc)^(b&cc),t2=S0+mj;h=g;g=f;f=e;e=d+t1;d=cc;cc=b;b=a;a=t1+t2;}c->h[0]+=a;c->h[1]+=b;c->h[2]+=cc;c->h[3]+=d;c->h[4]+=e;c->h[5]+=f;c->h[6]+=g;c->h[7]+=h;}
static void shi(SH*c){static const uint32_t H[8]={0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19};memcpy(c->h,H,32);c->len=0;c->n=0;}
static void shu(SH*c,const Byte*p,size_t n){c->len+=n;while(n){size_t k=64-c->n;if(k>n)k=n;memcpy(c->buf+c->n,p,k);c->n+=k;p+=k;n-=k;if(c->n==64){blk(c,c->buf);c->n=0;}}}
static void shf(SH*c,Byte*o){uint64_t bits=c->len*8;Byte pad=0x80;shu(c,&pad,1);Byte z=0;while(c->n!=56)shu(c,&z,1);Byte L[8];for(int i=0;i<8;i++)L[i]=(Byte)(bits>>(56-8*i));shu(c,L,8);for(int i=0;i<8;i++){o[4*i]=(Byte)(c->h[i]>>24);o[4*i+1]=(Byte)(c->h[i]>>16);o[4*i+2]=(Byte)(c->h[i]>>8);o[4*i+3]=(Byte)c->h[i];}}
static int refop(int a,int b){return mode==2 ? table[(a&15)*16+(b&15)] | (table[256+(a>>4)*16+(b>>4)]<<4) : 255^(a&b);}
static void le(Byte*b,int x){uint32_t u=(uint32_t)x;for(int j=0;j<4;j++)b[j]=(Byte)(u>>(8*j));}
static void oracle(void){
    for(int i=0;i<N;i++){
        int v=-1;
        if(E[i]){ if(i<3)v=IN[i]; else if(P[2*i]>=0&&P[2*i+1]>=0){int a=vals[P[2*i]],b=vals[P[2*i+1]]; if(a>=0&&b>=0)v=refop(a,b);} }
        vals[i]=v;
        Byte def[32]; SH c; shi(&c); Byte d[15+12]; memcpy(d,"TRUTH3/NAND/v1",15); le(d+15,i); le(d+19,P[2*i]); le(d+23,P[2*i+1]); shu(&c,d,27); shf(&c,def);
        Byte raw[107]; memset(raw,0,107); memcpy(raw,"NXSTATE1",8); memcpy(raw+8,def,32); raw[40]=(Byte)E[i]; raw[41]=(Byte)(v>=0); raw[42]=(Byte)(v<0?0:v);
        if(i>=3)for(int k=0;k<2;k++) if(P[2*i+k]>=0) memcpy(raw+43+32*k,ids[P[2*i+k]],32);
        shi(&c); shu(&c,raw,i<3?43:107); shf(&c,ids[i]);
    }
}
static char js[4096*200], js2[4096*200];
static int snap(Graph*g,char*buf){int r=snapshot_json(g,buf,4096*200); if(r<=0)FAIL("snapshot rc=%d",r); buf[r]=0; return r;}
/* parse "values" and "ids" out of snapshot and compare to oracle */
static void check_oracle(Graph*g,const char*who){
    oracle(); snap(g,js);
    const char*v=strstr(js,"\"values\":["); if(!v)FAIL("no values"); v+=10;
    for(int i=0;i<N;i++){ int x; if(!strncmp(v,"null",4)){x=-1;v+=4;} else {x=atoi(v); while(*v!=','&&*v!=']')v++;} if(x!=vals[i])FAIL("%s oracle value node %d got %d want %d",who,i,x,vals[i]); if(*v==',')v++; }
    const char*q=strstr(js,"\"ids\":["); if(!q)FAIL("no ids"); q+=7;
    for(int i=0;i<N;i++){ q++; char hx[65]; for(int k=0;k<32;k++)sprintf(hx+2*k,"%02x",ids[i][k]); if(strncmp(q,hx,64))FAIL("%s oracle id node %d",who,i); q+=65; if(*q==',')q++; }
    oracle_checks++;
}
static Graph *gs,*gd;
static void build(void){
    N=rr(3,600); mode=rr(0,2); int dens=rr(0,3);
    for(int i=0;i<3;i++){P[2*i]=P[2*i+1]=-1;IN[i]=rr(0,255);} 
    for(int i=0;i<N;i++)E[i]= rr(0,9)==0?0:1;
    for(int i=3;i<N;i++)for(int k=0;k<2;k++){
        int span = dens==0? i : dens==1? (i<8?i:8) : (i<40?i:40);
        int lo=i-span;
        P[2*i+k]= rr(0,11)==0 ? -1 : rr(lo,i-1);
    }
    for(int sel=0;sel<2;sel++){
        Graph*g=make_graph(N,sel,mode,P,E,IN,table); if(!g)FAIL("make_graph failed n=%d",N);
        if(sel)gs=g;else gd=g;
    }
    check_oracle(gs,"init-sel"); check_oracle(gd,"init-dense"); topo++;
}
static void compare(void){ int a=snap(gs,js),b=snap(gd,js2); if(a!=b||memcmp(js,js2,(size_t)a))FAIL("selective != dense"); checks++; }
static void negative(void){
    int before=snap(gs,js); memcpy(js2,js,(size_t)before);
    if(N<4){ refusals++; transitions+=0; return; }
    int rc; int e[8];
    switch(rr(0,11)){
    case 0: e[0]=2;e[1]=rr(3,N-1);e[2]=e[1];e[3]=0; rc=apply_batch(gs,1,e,NULL,NULL); if(rc!=-3)FAIL("self-cycle rc=%d",rc); break;
    case 1: e[0]=2;e[1]=rr(3,N-1);e[2]=0;e[3]=rr(e[1]+1,e[1]+50); rc=apply_batch(gs,1,e,NULL,NULL); if(rc!=-3)FAIL("fwd-cycle rc=%d",rc); break;
    case 2: e[0]=1;e[1]=N+rr(0,1000);e[2]=1;e[3]=0; rc=apply_batch(gs,1,e,NULL,NULL); if(rc!=-2)FAIL("oob rc=%d",rc); break;
    case 3: e[0]=1;e[1]=-rr(1,100);e[2]=1;e[3]=0; rc=apply_batch(gs,1,e,NULL,NULL); if(rc!=-2)FAIL("neg idx rc=%d",rc); break;
    case 4: e[0]=0;e[1]=rr(0,2);e[2]=rr(0,1)?rr(256,100000):-rr(1,1000);e[3]=0; rc=apply_batch(gs,1,e,NULL,NULL); if(rc!=-3)FAIL("bad byte rc=%d",rc); break;
    case 5: e[0]=rr(0,1)?3:-(rr(1,5));e[1]=0;e[2]=0;e[3]=0; rc=apply_batch(gs,1,e,NULL,NULL); if(rc!=-2)FAIL("bad kind rc=%d",rc); break;
    case 6: e[0]=1;e[1]=rr(0,N-1);e[2]=rr(2,77);e[3]=0; rc=apply_batch(gs,1,e,NULL,NULL); if(rc!=-3)FAIL("bad toggle rc=%d",rc); break;
    case 7: e[0]=2;e[1]=rr(0,2);e[2]=-1;e[3]=-1; rc=apply_batch(gs,1,e,NULL,NULL); if(rc!=-3)FAIL("rewire input rc=%d",rc); break;
    case 8: e[0]=0;e[1]=rr(3,N-1);e[2]=1;e[3]=0; rc=apply_batch(gs,1,e,NULL,NULL); if(rc!=-3)FAIL("input edit on gate rc=%d",rc); break;
    case 9: rc=apply_batch(gs,-rr(1,9),(const int*)e,NULL,NULL); if(rc!=-1)FAIL("neg m rc=%d",rc); break;
    case 10: rc=apply_batch(gs,1,NULL,NULL,NULL); if(rc!=-1)FAIL("null edits rc=%d",rc); break;
    case 11: /* valid edit followed by invalid one: whole batch must be refused atomically */
        e[0]=1;e[1]=rr(0,N-1);e[2]=E[e[1]]^1;e[3]=0; e[4]=2;e[5]=rr(3,N-1);e[6]=e[5];e[7]=0;
        rc=apply_batch(gs,2,e,NULL,NULL); if(rc!=-3)FAIL("partial batch rc=%d",rc); break;
    }
    refusals++;
    int after=snap(gs,js); if(after!=before||memcmp(js,js2,(size_t)before))FAIL("state changed after refusal");
    rc=apply_batch(NULL,0,e,NULL,NULL); if(rc!=-1)FAIL("null graph rc=%d",rc);
    refusals++;
}
static void make_negatives(void){
    int p[8]={-1,-1,-1,-1,-1,-1,0,1}, en[4]={1,1,1,1}, in[3]={1,2,3};
    if(make_graph(2,1,0,p,en,in,table))FAIL("n=2 accepted");
    if(make_graph(4,1,3,p,en,in,table))FAIL("mode=3 accepted");
    if(make_graph(4,2,0,p,en,in,table))FAIL("sel=2 accepted");
    if(make_graph(4,1,0,NULL,en,in,table))FAIL("null p accepted");
    if(make_graph(4,1,0,p,en,NULL,table))FAIL("null inputs accepted");
    int badin[3]={1,256,3}; if(make_graph(4,1,0,p,en,badin,table))FAIL("input 256 accepted");
    int baden[4]={1,1,1,2}; if(make_graph(4,1,0,p,baden,in,table))FAIL("enabled 2 accepted");
    int cyc[8]={-1,-1,-1,-1,-1,-1,3,0}; if(make_graph(4,1,0,cyc,en,in,table))FAIL("self parent accepted");
    int fwd[8]={-1,-1,-1,-1,-1,-1,0,7}; if(make_graph(4,1,0,fwd,en,in,table))FAIL("forward parent accepted");
    int low[8]={-1,-1,-1,-1,-1,-1,-2,0}; if(make_graph(4,1,0,low,en,in,table))FAIL("parent -2 accepted");
    refusals+=10;
    Byte out[65536];
    if(sweep(3,table,out)!=-1||sweep(-1,table,out)!=-1||sweep(0,NULL,out)!=-1||sweep(0,table,NULL)!=-1)FAIL("sweep bad args accepted");
    refusals+=4;
}
int main(int argc,char**argv){
    long T=argc>1?atol(argv[1]):5000; const char*tp=argc>2?argv[2]:"split.bin";
    FILE*f=fopen(tp,"rb"); if(!f||fread(table,1,512,f)!=512){fprintf(stderr,"split.bin\n");return 2;} fclose(f);
    make_negatives();
    build();
    int per = 25;
    while(transitions<T){
        if(transitions>0 && transitions%per==0){ release_graph(gs); release_graph(gd); build(); }
        if(rr(0,6)==0){ negative(); transitions++; continue; }
        int m=rr(0,6); int ed[4*6];
        for(int j=0;j<m;j++){
            int kind = N<4? rr(0,1) : rr(0,4);
            if(kind==0){int i=rr(0,2); ed[4*j]=0;ed[4*j+1]=i;ed[4*j+2]=rr(0,255);ed[4*j+3]=0; IN[i]=ed[4*j+2];}
            else if(kind==1){int i=rr(0,N-1); int a=rr(0,3)==0?0:1; if(rr(0,5)==0)a=0; ed[4*j]=1;ed[4*j+1]=i;ed[4*j+2]=a;ed[4*j+3]=0; E[i]=a;}
            else if(kind==2 && rr(0,9)==0){ /* withdrawal of an input then later reissue handled by toggle */ int i=rr(0,2); ed[4*j]=1;ed[4*j+1]=i;ed[4*j+2]=0;ed[4*j+3]=0; E[i]=0;}
            else {int i=rr(3,N-1); int a= rr(0,11)==0?-1:rr(0,i-1), b= rr(0,11)==0?-1:rr(0,i-1); ed[4*j]=2;ed[4*j+1]=i;ed[4*j+2]=a;ed[4*j+3]=b; P[2*i]=a;P[2*i+1]=b;}
        }
        Byte mask[4096]; uint64_t t[3];
        int a=apply_batch(gs,m,m?ed:(int[]){0},t,mask), b=apply_batch(gd,m,m?ed:(int[]){0},t,NULL);
        if(a<0||b!=N)FAIL("apply rc sel=%d dense=%d m=%d",a,b,m);
        if(a>N)FAIL("dirty count > n");
        transitions++;
        compare();
        if(transitions%10==0){check_oracle(gs,"sel");check_oracle(gd,"dense");}
    }
    release_graph(gs); release_graph(gd);
    printf("SANITIZER_SWEEP_PASS transitions=%ld topologies=%ld sel_dense_compares=%ld oracle_checks=%ld refusals=%ld\n",transitions,topo,checks,oracle_checks,refusals);
    return 0;
}
