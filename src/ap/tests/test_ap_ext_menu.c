/* Installed Zero-8K AP instructions under QEMU, native std::map insertions.
 * Exercises 6-row Extended Format (5593..5598, incl. 5.8K) on native format=6/8 base,
 * all 7 native std::map inserts, 4 layout buffers, 4230+1 restriction table
 * + HS4K 24p (idx=117) gate, ext_confirm (incl. 24p->60p/50p auto-switch),
 * and ext_file_format_confirm exit back to stock XAVC HS 4K (6->6). */
#define REPLAY_MAX_PAGES 128
#define main unused_registry_main
#include "../../../reverse/recording/replay_recording_menu_registry.c"
#undef main

typedef void (*Insert)(Map *, void *, void *);
static const struct Binding { uint64_t map, insert, data; unsigned count, wide; } tables[] = {
    {0x7614238,0x1CD0D90,0x50D6F80,1473,1},
    {0x7614148,0x1CD0FE4,0x50DCB90,5591,1},
    {0x7614208,0x1CD1934,0x3EB07A0,5591,0},
    {0x7614358,0x1CD253C,0x3ED5C28,1589,0},
    {0x7614388,0x1CD2730,0x3ED8DD0,1589,0},
    {0x76142F8,0x1CD29F8,0x3EDBF78,5591,0},
    {0x7614328,0x1CD2BEC,0x3EE6E30,5591,0},
};
static unsigned boot_calls, display_calls, requests, rate_requests, model = 6, hs4k_rate = 0, shd_rate = 0, target, target_rate;
static unsigned enqueue_apsc_calls, enqueue_fmt_calls;
static unsigned page_blocked, item_blocked, shd_item_blocked, item_checks, shd_item_checks;
static unsigned (*get_selection)(void);
static unsigned page_restriction(void) { return page_blocked; }
static unsigned item_restriction(void) { ++item_checks; return item_blocked; }
static unsigned shd_item_restriction(void) { ++shd_item_checks; return shd_item_blocked; }
static unsigned get_hs4k_rate(void) { return hs4k_rate; }
static unsigned get_shd_rate(void) { return shd_rate; }
static void stage_hs_rate(unsigned rate) { hs4k_rate = rate; }
static void stage_hd_rate(unsigned rate) { shd_rate = rate; }
static void request_rate(uintptr_t *object, unsigned rate) {
    assert(*object == load_base + 0x7FC7C20);
    ++rate_requests; target_rate = rate;
    if (model == 8) shd_rate = rate; else hs4k_rate = rate;
}
static void stub_enqueue_apsc(const uint32_t *msg) {
    assert(msg[0] == 0x71u && msg[1] == 1u && msg[2] == 0u && msg[3] == 0u);
    ++enqueue_apsc_calls;
}
static void stub_enqueue_fmt(const uint32_t *msg) {
    assert(msg[0] == 0xF3u && msg[1] == 1u && msg[2] == 0u && msg[3] == 0u);
    ++enqueue_fmt_calls;
}
static unsigned dlopen_calls;
static int stub_close(int fd) { (void)fd; return 0; }
static void *stub_dlopen(const char *path, int flags) {
    /* ext_open is stubbed to return -1 -> ext_load_raw_plugin falls back to /usr/lib/liba7iv_loader.so */
    assert(flags == 2 && path != NULL);
    assert(dlopen_calls == 0 && strcmp(path, "/usr/lib/liba7iv_loader.so") == 0);
    ++dlopen_calls;
    return NULL;
}
static void *stub_dlsym(void *h, const char *s) { (void)h; (void)s; return NULL; }
static unsigned icon_create_attempts;
static void stub_imgdata_ctor(void *p) { (void)p; }
static void stub_imgdata_dtor(void *p) { (void)p; }
static void stub_create_img_param_ctor(void *p, unsigned w, unsigned h, int f) { (void)p; (void)w; (void)h; (void)f; }
static void stub_resmgr_create_image(void *p, void *img) { (void)p; (void)img; ++icon_create_attempts; }
static void *stub_imgdata_sys_get(void *img) { (void)img; return NULL; }
static void *stub_gfximg_get_internal(void *g) { (void)g; return NULL; }
static int stub_bmp_write_lock(void *b, int m, void **p) { (void)b; (void)m; if (p) *p = NULL; return -1; }
static void stub_bmp_write_unlock(void *b) { (void)b; }
static unsigned stub_imgdata_get_res_id(void *img) { (void)img; return 0xFFFFFFFFu; }
static int stub_osal_valloc(unsigned q, void **m, unsigned sz, unsigned fl) { (void)q; (void)sz; (void)fl; if (m) *m = NULL; return -1; }
static int stub_osal_snd(unsigned q, void *m) { (void)q; (void)m; return 0; }
static int stub_osal_free(unsigned q, void *m) { (void)q; (void)m; return 0; }
static uintptr_t find(unsigned table, uint64_t key) {
    const struct Binding *b = &tables[table];
    uintptr_t node = ((Map *)(load_base + b->map))->root;
    while (node) {
        uint64_t k = b->wide ? *(uint64_t *)(node+32) : *(uint32_t *)(node+32);
        if (k == key) return b->wide ? *(uint64_t *)(node+40) : *(uint32_t *)(node+36);
        node = *(uintptr_t *)(node + (k < key ? 24 : 16));
    }
    return 0;
}
static unsigned row_item(unsigned n) { return n==7?5610:5593+n; }
static void original_records(unsigned t, uintptr_t node, Record *out, unsigned *count) {
    if (!node) return;
    original_records(t,*(uintptr_t *)(node+16),out,count);
    uint64_t k=tables[t].wide?*(uint64_t *)(node+32):*(uint32_t *)(node+32);
    unsigned added=(t==0||t==3)?k==1589:t==4?k==1567:((k>=5593&&k<=5599)||k==5610);
    if (!added) {
        assert(*count<tables[t].count);
        out[(*count)++]=(Record){k,tables[t].wide?*(uint64_t *)(node+40):*(uint32_t *)(node+36)};
    }
    original_records(t,*(uintptr_t *)(node+24),out,count);
}
static int compare_record(const void *a,const void *b) {
    const Record *x=a,*y=b;
    if (x->key!=y->key) return x->key<y->key?-1:1;
    return x->value==y->value?0:x->value<y->value?-1:1;
}
static uint64_t factory_boot(void) {
    if (boot_calls++ == 0) {
        assert(!*(unsigned *)(load_base + 0x8F60000));
        for (unsigned i = 0; i < 7; ++i) {
            const struct Binding *b = &tables[i];
            Map m = {0}; m.left = m.right = load_base + b->map + 8;
            write_ram(load_base + b->map, &m, sizeof(m));
            size_t size = b->count * (b->wide ? 16 : 8);
            void *records = malloc(size); assert(records);
            memcpy(records, official(b->data,size),size);
            if (b->wide) for (unsigned j=0;j<b->count;++j) ((Record *)records)[j].value += load_base;
            ((Insert)(load_base+b->insert))((Map *)(load_base+b->map),records,(char *)records+size);
            free(records);
        }
    }
    return UINT64_C(0x1122334455667788);
}
static unsigned get_format(void) { return model; }
static unsigned expect_req_sel;
static void request_format(uintptr_t *object, unsigned fmt) {
    assert(*object == load_base + 0x7FC7C20);
    unsigned selection=*(unsigned *)(load_base+0x8F60008);
    assert(selection==expect_req_sel);
    ++requests; target = fmt; model = fmt;
    *(unsigned *)(load_base + 0x7FEAED0) = fmt;
}
static unsigned display_count = 7, display_parent = 1;
static uint64_t factory_display(uintptr_t *util, unsigned type, uint32_t *d) {
    assert(*util == load_base + 0x58F7A68 && type <= 30);
    ++display_calls;
    memset(d,0,32328);
    d[0] = (display_count+6)/7+1; d[1] = 1; d[2] = 2; d[8074] = 2;
    d[3] = 0x200606e; d[4] = 0; d[5] = display_count;
    for (unsigned i=0;i<display_count;++i) { d[6+2*i] = 100+i; d[7+2*i] = i/7+1; }
    if (display_parent) d[6] = 34;
    d[66] = 0x200606f; d[67] = 1; d[68] = 1; d[69] = 800; d[70] = (display_count+6)/7+1;
    return UINT64_C(0x8877665544332211);
}
static void relocate(uint64_t lo, uint64_t hi) {
    Elf64_Ehdr *eh = (Elf64_Ehdr *)image;
    Elf64_Shdr *sh = (Elf64_Shdr *)(image+eh->e_shoff);
    for (unsigned i=0;i<eh->e_shnum;++i) if (sh[i].sh_type == SHT_RELA) {
        Elf64_Rela *r = (Elf64_Rela *)(image+sh[i].sh_offset);
        for (unsigned j=0;j<sh[i].sh_size/sizeof(*r);++j)
            if (r[j].r_offset>=lo && r[j].r_offset<hi) {
                assert(ELF64_R_TYPE(r[j].r_info) == R_AARCH64_RELATIVE);
                pointer(r[j].r_offset,load_base+r[j].r_addend);
            }
    }
}
int main(int argc,char **argv) {
    assert(argc==4); load_base = strtoull(argv[3],NULL,0);
    const unsigned row_count = 8;
    FILE *f=fopen(argv[1],"rb"); assert(f && !fseek(f,0,SEEK_END));
    image_size=ftell(f); rewind(f); image=malloc(image_size);
    assert(image && fread(image,1,image_size,f)==image_size); fclose(f);
    void *lib=dlopen(argv[2],RTLD_NOW|RTLD_LOCAL); assert(lib);
    code(0x1CD0000,0x1CD4000);
    code(0x320E15C,0x320EA74); code(0x354B498,0x354B930); code(0x27D568C,0x27D5CE4); code(0x3209AA4,0x3209CBC);
    code(0x272B608,0x272B888); code(0x31761C4,0x3177FAC);
    code(0x379BFFC,0x379CD7C); code(0x37ABF60,0x37AC56C); code(0x37A39B8,0x37A3DE8); code(0x37A2D40,0x37A3150);
    code(0x379F570,0x379FFD8);
    { Elf64_Ehdr *eh=(Elf64_Ehdr *)image; Elf64_Phdr *ph=(Elf64_Phdr *)(image+eh->e_phoff);
      code(0x50BBA00, ph[0].p_vaddr + ph[0].p_filesz); }
    code(0x17379B0,0x17379B4); code(0x1C15BF0,0x1C15C24); code(0x1C9F054,0x1C9F07C);
    code(0x594DF48,0x594E008); relocate(0x594DF48,0x594E008);
    code(0x4007870,0x40079F0);
    code(0x510D408,0x5115838); relocate(0x510D408,0x5115838);
    pointer(0x59EA9A8,load_base+0x58F7A58);
    pointer(0x5A58C30,0);
    unsigned char bss[4096]={0}; write_ram(load_base+0x8F60000,bss,sizeof(bss));
    unsigned exp_val = 7; write_ram(load_base+0x8002E68,&exp_val,4); /* Movie M */
    unsigned sw_val = 1; write_ram(load_base+0x8002328,&sw_val,4);   /* Movie/S&Q dial */
    unsigned dr_val = 1; write_ram(load_base+0x7FE28D8,&dr_val,4);   /* direct_rec OFF */
    unsigned std_val = 0; write_ram(load_base+0x8003548,&std_val,4);
    unsigned fmt_init = 6; write_ram(load_base+0x7FEAED0,&fmt_init,4);
    write_ram(load_base+0x7FEAF48,&hs4k_rate,4);
    write_ram(load_base+0x7FEAF98,&shd_rate,4);
    imported(lib,0x1715F50,"_ZSt18_Rb_tree_decrementPSt18_Rb_tree_node_base");
    imported(lib,0x1715780,"_ZSt18_Rb_tree_incrementPSt18_Rb_tree_node_base");
    imported(lib,0x1717B20,"_Znwm");
    imported(lib,0x1715950,"_ZSt29_Rb_tree_insert_and_rebalancebPSt18_Rb_tree_node_baseS0_RS_");
    trampoline(0x1731F40,factory_boot); trampoline(0x1C07D70,factory_display);
    trampoline(0x1C34968,get_format); trampoline(0x26D43FC,request_format);
    trampoline(0x1C360E0,get_hs4k_rate); trampoline(0x1C361D0,get_shd_rate);
    trampoline(0x264E0B4,request_rate);
    trampoline(0x1CCB6BC,stage_hs_rate); trampoline(0x1CCB5B4,stage_hd_rate);
    trampoline(0x24F1014,stub_enqueue_apsc); trampoline(0x24EF9BC,stub_enqueue_fmt);
    trampoline(0x1C83604,page_restriction); trampoline(0x1C8378C,item_restriction);
    trampoline(0x1C8371C,shd_item_restriction);
    trampoline(0x1716310,stub_dlopen);
    trampoline(0x17166A0,stub_dlsym);
    trampoline(0x17173F0,stub_close);
    trampoline(0x1715380,stub_imgdata_ctor);
    trampoline(0x1715BC0,stub_imgdata_dtor);
    trampoline(0x17172B0,stub_create_img_param_ctor);
    trampoline(0x1715FD0,stub_resmgr_create_image);
    trampoline(0x1714DD0,stub_imgdata_sys_get);
    trampoline(0x1715510,stub_gfximg_get_internal);
    trampoline(0x1717830,stub_bmp_write_lock);
    trampoline(0x1716D20,stub_bmp_write_unlock);
    trampoline(0x1716900,stub_imgdata_get_res_id);
    trampoline(0x1718130,stub_osal_valloc);
    trampoline(0x17169C0,stub_osal_snd);
    trampoline(0x1718450,stub_osal_free);
    /* Missing sidecar fixture; detailed POSIX behavior runs under Unicorn. */
    uint32_t missing[]={0x12800000,0xD65F03C0};
    write_ram(load_base+0x1715170,missing,sizeof(missing));
    unsigned *selected=(void *)(load_base+0x8F60008);
    unsigned *preference=(void *)(load_base+0x8F6000C);
    *preference=2;
    uint64_t (*init)(void)=(void *)(load_base+0x17379B0);
    assert(init()==UINT64_C(0x1122334455667788) && boot_calls==1);
    assert(dlopen_calls==1);
    assert(init()==UINT64_C(0x1122334455667788) && boot_calls==2);
    assert(*selected==0 && *preference==2);
    for (unsigned i=0;i<7;++i) {
        const struct Binding *b=&tables[i];
        assert(((Map *)(load_base+b->map))->count==b->count+((i==0||i==3||i==4)?1:row_count));
        unsigned char *r=official(b->data,b->count*(b->wide?16:8));
        Record *expected=malloc(b->count*sizeof(Record)),*actual=malloc(b->count*sizeof(Record));
        assert(expected && actual);
        for (unsigned j=0;j<b->count;++j) {
            uint64_t key=b->wide?((Record *)r)[j].key:((uint32_t *)r)[j*2];
            uint64_t value=b->wide?((Record *)r)[j].value+load_base:((uint32_t *)r)[j*2+1];
            expected[j]=(Record){key,value};
        }
        unsigned count=0;
        original_records(i,((Map *)(load_base+b->map))->root,actual,&count);
        assert(count==b->count);
        qsort(expected,count,sizeof(Record),compare_record); qsort(actual,count,sizeof(Record),compare_record);
        assert(!memcmp(expected,actual,count*sizeof(Record))); free(expected); free(actual);
    }
    uintptr_t page=find(0,1589), rows=find(1,5593);
    assert(page==load_base+0x8F60018 && rows==load_base+0x8F600D8);
    for (unsigned n=0;n<row_count;++n) {
        unsigned it=row_item(n);
        assert(find(1,it)==rows+128*n && find(2,it)==1567);
        assert(find(5,it)==it && find(6,it)==it);
    }
    for (unsigned raw_it=5600;raw_it<=5609;++raw_it) assert(find(1,raw_it)==0);
    assert(find(3,1589)==1567 && find(4,1567)==1589);
    assert(*(uint32_t *)(page+84)==row_count && *(uintptr_t *)(page+88)==rows);
    assert(*(uint32_t *)page==0x0200FFF1);
    unsigned (*screen)(void)=(void *)*(uintptr_t *)(page+152);
    for (model=0;model<12;++model) assert(screen()==749);
    model=6;
    assert(*(uintptr_t *)(page+168)==load_base+0x1C83604);
    unsigned (*page_restr)(void)=(void *)*(uintptr_t *)(page+168);
    assert(page_restr()==0); page_blocked=3; assert(page_restr()==3); page_blocked=0;
    for (unsigned n=0;n<row_count;++n) {
        uint32_t *r=(void *)(rows+128*n);
        unsigned it=row_item(n);
        assert(r[0]==it && r[1]==it && r[13]==n && r[16]==0x3B98);
        assert(r[2]==(n?0x0200FFF1+n:0x0200871F));
        assert(r[3]==((n==3||n==5)?0x02002A75U:0x020024D5U));
        assert(r[8]==((n==3||n==5)?0x02003A7FU:0x02003A78U));
        for (unsigned c=0;c<20;++c)
            assert(*(uint16_t *)((char *)r+68+2*c)==(n?1:0));
        assert(*(uint16_t *)((char *)r+116)==(n>=6?4232:(n>=4?(4232+n-4):(n==3?106:4231))));
    }
    uintptr_t (*restriction)(unsigned)=(void *)(load_base+0x1C9F054);
    for (unsigned i=0;i<4230;++i) assert(restriction(i)==*(uintptr_t *)(load_base+0x510D408+8*i));
    assert(!restriction(4230));
    uintptr_t cb=restriction(4231); assert(cb==load_base+0x1C8378C);
    assert(((unsigned (*)(void))cb)()==0);
    item_blocked=2; assert(((unsigned (*)(void))cb)()==2); item_blocked=0;
    assert(restriction(0x10000+4231)==cb);
    /* HS4K 24p (idx=117) blocked iff selected in {1,2}; XAVC S HD 30/25/24/120/100p (131..135) blocked iff selected==3 */
    *(unsigned *)(load_base + 0x7FEAED0) = 6;
    *selected = 1;
    uintptr_t cb117 = restriction(117);
    assert(cb117 != *(uintptr_t *)(load_base+0x510D408+8*117) && ((unsigned (*)(void))cb117)()==1);
    for (unsigned idx=129; idx<=135; ++idx)
        assert(restriction(idx)==*(uintptr_t *)(load_base+0x510D408+8*idx));
    *(unsigned *)(load_base + 0x7FEAED0) = 8;
    *selected = 3;
    assert(restriction(117)==*(uintptr_t *)(load_base+0x510D408+8*117));
    assert(restriction(129)==*(uintptr_t *)(load_base+0x510D408+8*129));
    assert(restriction(130)==*(uintptr_t *)(load_base+0x510D408+8*130));
    for (unsigned idx=131; idx<=135; ++idx) {
        uintptr_t cbs = restriction(idx);
        assert(cbs != *(uintptr_t *)(load_base+0x510D408+8*idx) && ((unsigned (*)(void))cbs)()==1);
    }
    *(unsigned *)(load_base + 0x7FEAED0) = 6;
    *selected = 0;
    assert(restriction(117)==*(uintptr_t *)(load_base+0x510D408+8*117));
    for (unsigned idx=131; idx<=135; ++idx)
        assert(restriction(idx)==*(uintptr_t *)(load_base+0x510D408+8*idx));
    uint64_t (*display)(unsigned,void *)=(void *)(load_base+0x1C15BF0);
    const uintptr_t buffers[]={0x7E49C08,0x7E51A50,0x7E599D8,0x7E61960};
    uint32_t before[8082], expected[8082];
    uintptr_t util=load_base+0x58F7A68;
    factory_display(&util,0,before); memcpy(expected,before,sizeof(expected));
    memmove(expected+10,expected+8,6*8); expected[8]=1567; expected[9]=1;
    expected[5]=8; expected[21]=2; expected[70]=3; expected[0]=3;
    for (unsigned i=0;i<4;++i) {
        write_ram(load_base+buffers[i],before,sizeof(before));
        assert(display(0,(void *)(load_base+buffers[i]))==UINT64_C(0x8877665544332211));
        assert(!memcmp((void *)(load_base+buffers[i]),expected,sizeof(expected)));
        assert(display(0,(void *)(load_base+buffers[i]))==UINT64_C(0x8877665544332211));
        assert(!memcmp((void *)(load_base+buffers[i]),expected,sizeof(expected)));
    }
    for (unsigned type=0;type<=30;++type) {
        uint32_t local[8082]; void *out=type?(void *)(load_base+buffers[0]):local;
        display(type,out); assert(!memcmp(out,before,sizeof(before)));
    }
    display_count=30; display(0,(void *)(load_base+buffers[0]));
    assert(((uint32_t *)(load_base+buffers[0]))[5]==30);
    display_count=7; display_parent=0;
    display(0,(void *)(load_base+buffers[0])); assert(((uint32_t *)(load_base+buffers[0]))[5]==7);
    void (*confirm)(unsigned)=(void *)*(uintptr_t *)(page+136);
    unsigned (*get)(void)=(void *)*(uintptr_t *)(page+120);
    get_selection=get;
    for (model=0;model<=11;++model) {
        assert(get()==0 && *selected==0);
        assert(*preference==2);
    }
    model=7; *selected=0; *preference=0;
    item_blocked=1; unsigned checks=item_checks;
    confirm(5594); assert(requests==0 && *selected==0 && item_checks==checks+1);
    item_blocked=0;
    /* Confirm 5593 (hidden off row), RAW plugin items 5600..5608, and out-of-range items are ignored */
    confirm(5593); confirm(5592); confirm(5600); confirm(5608); confirm(5611); assert(requests==0);
    /* Confirm 5594 with HS4K rate=4 (24p) auto-switches rate to 0 (NTSC 60p) */
    hs4k_rate = 4; std_val = 0; write_ram(load_base+0x8003548,&std_val,4);
    expect_req_sel = 1;
    confirm(5594);
    assert(requests==1 && target==6 && *selected==1 && *preference==1 && get()==1);
    assert(rate_requests==1 && target_rate==0 && hs4k_rate==0);
    assert(enqueue_apsc_calls==1 && enqueue_fmt_calls==1);
    /* Confirm 5595 (3.5K OG) MUST refuse cleanly when /dev/mem is unavailable,
     * while 5596 (XAVC S 3.5K HD) switches to native format=8 and auto-switches rate 5(120p)->0(60p). */
    confirm(5595);
    assert(requests==1 && *selected==1 && *preference==1 && get()==1);
    shd_rate = 5; /* 120p -> must auto-switch to NTSC 60p (0) */
    expect_req_sel = 3;
    confirm(5596);
    assert(requests==2 && target==8 && model==8 && *selected==3 && *preference==3 && get()==3);
    assert(rate_requests==2 && target_rate==0 && shd_rate==0);
    assert(enqueue_apsc_calls==2 && enqueue_fmt_calls==2);
    /* Confirming stock XAVC S HD (8->8) clears Extended Format via 0x1CD2F40
     * and explicitly enqueues APS-C (0x71) + movie format (0xF3) for immediate 8->8 resync. */
    uintptr_t svc = load_base + 0x7FC7C20;
    void (*ff_confirm)(uintptr_t *, unsigned) = (void *)(load_base + 0x1CD2F40);
    uint32_t insn = *(uint32_t *)(load_base + 0x1CD2F40);
    assert((insn >> 26) == 0x25);
    int32_t imm26 = ((int32_t)(insn << 6)) >> 6;
    ff_confirm = (void *)(load_base + 0x1CD2F40 + (int64_t)imm26 * 4);
    expect_req_sel = 0;
    ff_confirm(&svc, 8);
    assert(requests==3 && target==8 && *selected==0 && *preference==0 && get()==0);
    assert(enqueue_apsc_calls==3 && enqueue_fmt_calls==3);
    /* Re-confirming 5596 from stock XAVC S HD 60p (8->8 same-rate) sends 0x71 before direct-target request */
    expect_req_sel = 3;
    confirm(5596);
    assert(requests==4 && target==8 && *selected==3 && *preference==3 && get()==3);
    assert(enqueue_apsc_calls==4 && enqueue_fmt_calls==3);
    /* Switching to 5594 (8->6 ext-to-ext same-rate): direct-target request with zero redundant 0x71/0xF3 */
    expect_req_sel = 1;
    confirm(5594);
    assert(requests==5 && target==6 && *selected==1 && *preference==1 && get()==1);
    assert(enqueue_apsc_calls==4 && enqueue_fmt_calls==3);
    /* Exiting to stock XAVC HS 4K (6->6) enqueues 0x71 + 0xF3 */
    expect_req_sel = 0;
    ff_confirm(&svc, 6);
    assert(requests==6 && target==6 && *selected==0 && *preference==0 && get()==0);
    assert(enqueue_apsc_calls==5 && enqueue_fmt_calls==4);
    /* Switching back from stock XAVC HS 4K 60p (model=6, rate=0) -> 5594 sends 0x71 before direct-target request */
    expect_req_sel = 1;
    confirm(5594);
    assert(requests==7 && target==6 && *selected==1 && *preference==1 && get()==1);
    assert(enqueue_apsc_calls==6 && enqueue_fmt_calls==4);
    /* Non-Movie modes (S&Q=12/16, Photo=0): hide menu 1567, unblock HS4K 24p (117) & SHD rates (131..135),
     * ext_get() returns 0 without clobbering preference, and ext_confirm() is a no-op. */
    display_count=7; display_parent=1;
    const unsigned non_movie_modes[] = {0, 4, 10, 12, 14, 16};
    for (unsigned i=0; i<sizeof(non_movie_modes)/sizeof(non_movie_modes[0]); ++i) {
        unsigned nm = non_movie_modes[i];
        write_ram(load_base+0x8002E68,&nm,4);
        write_ram(load_base+buffers[0],before,sizeof(before));
        assert(display(0,(void *)(load_base+buffers[0]))==UINT64_C(0x8877665544332211));
        assert(!memcmp((void *)(load_base+buffers[0]),before,sizeof(before)));
        assert(restriction(117)==*(uintptr_t *)(load_base+0x510D408+8*117));
        assert(get()==0 && *selected==1 && *preference==1);
        confirm(5596);
        assert(requests==7 && *selected==1 && *preference==1);
    }
    /* Return to Movie mode (exp=15 = Movie Auto) -> seamlessly restores layout, get(), and 24p gate */
    exp_val = 15; write_ram(load_base+0x8002E68,&exp_val,4);
    write_ram(load_base+buffers[0],before,sizeof(before));
    assert(display(0,(void *)(load_base+buffers[0]))==UINT64_C(0x8877665544332211));
    assert(!memcmp((void *)(load_base+buffers[0]),expected,sizeof(expected)));
    assert(get()==1 && *selected==1 && *preference==1);
    assert(restriction(117)!=*(uintptr_t *)(load_base+0x510D408+8*117));
    printf("{\"status\":\"PASS_AP_EXT_MENU_QEMU\",\"base\":\"%#" PRIxPTR
        "\",\"native_maps\":7,\"layout_buffers\":4,\"original_callbacks\":4230,"
        "\"private_text_ids\":true,\"screen_749\":true,\"native_restrictions\":true,"
        "\"hs4k_24p_gate\":true,\"shd_rate_gate\":true,\"file_format_exit_6_and_8\":true,\"sq_hidden_gated\":true,\"rows\":%u}\n",load_base,row_count);
    return 0;
}
