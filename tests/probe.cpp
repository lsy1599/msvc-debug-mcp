// 边界测试探针：一个程序多种故障模式，供 ../run_tests.py 使用。
// 用法：probe.exe <mode> [参数]
//   exit sleep <s> stdin spam prompt unicode args
//   crash-av crash-throw crash-abort crash-stack crash-fpe
//   loop deadlock threads deep <n> big <n> structs
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <map>
#include <string>
#include <vector>
#include <thread>
#include <mutex>
#include <chrono>
#include <stdexcept>

#ifdef _WIN32
#include <windows.h>
#endif

long g_sink = 0;   // 给数据断点测试用
std::vector<int> g_big;
std::string g_text = "\xE4\xB8\xAD\xE6\x96\x87 \xF0\x9F\x98\x80 error: 404";
int g_deep_depth = 0;

struct Item {
    int id;
    std::string name;
    std::vector<int> scores;
};

struct Link {
    int value;
    Link *next;
};

struct Tree {
    int value;
    Tree *left;
    Tree *right;
};

Item g_items[2];
std::vector<Item> g_customers;
std::map<std::string, std::vector<int> > g_graph;
Link *g_list = nullptr;
Tree *g_tree = nullptr;

extern "C" __declspec(noinline) void anchor(int id_unit) {
    volatile int slot = id_unit;
    (void)slot;
}

__declspec(noinline) void fill_structs() {
    g_items[0].id = 1;
    g_items[0].name = "alpha";
    g_items[0].scores = {90, 85, 77};
    g_items[1].id = 2;
    g_items[1].name = "beta";
    g_items[1].scores = {60, 70};
    g_customers.assign(g_items, g_items + 2);
    g_graph["left"] = {1, 2};
    g_graph["right"] = {3};

    static Link c{3, nullptr};
    static Link b{2, &c};
    static Link a{1, &b};
    c.next = &a;                 // 故意成环，给 inspect 环检测
    g_list = &a;

    static Tree leaf_l{2, nullptr, nullptr};
    static Tree leaf_r{3, nullptr, nullptr};
    static Tree root{1, &leaf_l, &leaf_r};
    g_tree = &root;
    anchor(12);
}

__declspec(noinline) void recurse_forever(int n) {
    volatile char pad[2048];
    pad[0] = (char)n;
    recurse_forever(n + 1 + (int)pad[0] * 0);
}

__declspec(noinline) void bump(int v) { g_sink += v; }

__declspec(noinline) void deep_chain(int n) {
    std::string tag = "level-" + std::to_string(n);
    g_deep_depth = n;
    if (n <= 0) {
        anchor(10);
        return;
    }
    deep_chain(n - 1);
    (void)tag.size();
}

int main(int argc, char **argv) {
    const char *mode = argc > 1 ? argv[1] : "exit";

    if (!std::strcmp(mode, "exit")) {
        return 0;
    }
    if (!std::strcmp(mode, "sleep")) {
        int sec = argc > 2 ? std::atoi(argv[2]) : 3;
        std::this_thread::sleep_for(std::chrono::seconds(sec));
        anchor(1);
        return 0;
    }
    if (!std::strcmp(mode, "stdin")) {
        std::string line;
        if (std::getline(std::cin, line))
            std::printf("got: %s\n", line.c_str());
        else
            std::printf("no stdin\n");
        anchor(2);
        return 0;
    }
    if (!std::strcmp(mode, "spam")) {
        for (int i = 0; i < 100000; ++i)
            std::printf("line %d\n", i);
        anchor(3);
        return 0;
    }
    if (!std::strcmp(mode, "spam-unicode")) {
        for (int i = 0; i < 2000; ++i)
            std::printf("\xE4\xB8\xAD\xE6\x96\x87 line %d \xF0\x9F\x98\x80\n", i);
        anchor(11);
        return 0;
    }
    if (!std::strcmp(mode, "prompt")) {
        for (int i = 0; i < 5; ++i)
            std::printf("0:000> fake prompt %d\n", i);
        std::fflush(stdout);
        anchor(4);
        std::this_thread::sleep_for(std::chrono::seconds(3));
        return 0;
    }
    if (!std::strcmp(mode, "unicode")) {
        std::printf("%s\n", g_text.c_str());
        anchor(5);
        return 0;
    }
    if (!std::strcmp(mode, "args")) {
        for (int i = 0; i < argc; ++i)
            std::printf("argv[%d]=%s\n", i, argv[i]);
        anchor(6);
        return 0;
    }
    if (!std::strcmp(mode, "crash-av")) {
        volatile int *p = nullptr;
        *p = 42;
        return 0;
    }
    if (!std::strcmp(mode, "crash-throw")) {
        throw std::runtime_error("probe boom");
    }
    if (!std::strcmp(mode, "crash-abort")) {
        std::abort();
    }
    if (!std::strcmp(mode, "crash-stack")) {
        recurse_forever(0);
        return 0;
    }
    if (!std::strcmp(mode, "crash-fpe")) {
        volatile int a = 1, b = 0;
        volatile int c = a / b;
        return c;
    }
    if (!std::strcmp(mode, "loop")) {
        volatile long spin = 0;
        while (true)
            spin = spin + 1;
        return (int)spin;
    }
    if (!std::strcmp(mode, "deadlock")) {
        std::mutex m1, m2;
        std::thread t1([&] {
            std::lock_guard<std::mutex> a(m1);
            std::this_thread::sleep_for(std::chrono::milliseconds(150));
            std::lock_guard<std::mutex> b(m2);
        });
        std::thread t2([&] {
            std::lock_guard<std::mutex> a(m2);
            std::this_thread::sleep_for(std::chrono::milliseconds(150));
            std::lock_guard<std::mutex> b(m1);
        });
        t1.join();
        t2.join();
        return 0;
    }
    if (!std::strcmp(mode, "threads")) {
        std::vector<std::thread> pool;
        for (int i = 0; i < 8; ++i)
            pool.emplace_back([i] {
                std::this_thread::sleep_for(std::chrono::milliseconds(200 + i));
            });
        for (auto &t : pool)
            t.join();
        anchor(7);
        return 0;
    }
    if (!std::strcmp(mode, "deep")) {
        int n = argc > 2 ? std::atoi(argv[2]) : 300;
        deep_chain(n);
        return 0;
    }
    if (!std::strcmp(mode, "write-g")) {
        for (int i = 0; i < 5; ++i)
            bump(i + 1);
        anchor(9);
        return 0;
    }
    if (!std::strcmp(mode, "big")) {
        int n = argc > 2 ? std::atoi(argv[2]) : 50000;
        g_big.reserve(n);
        for (int i = 0; i < n; ++i)
            g_big.push_back(i);
        anchor(8);
        return 0;
    }
    if (!std::strcmp(mode, "structs")) {
        fill_structs();
        return 0;
    }

    std::printf("unknown mode: %s\n", mode);
    return 2;
}
