# FM-Agent Concurrency-v2 分阶段开发方案

## 一句话总览

1. **Stage 1 — Trust Core**：先定义什么证据有资格产生什么结论，并打通“真实源码 → LLVM bitcode → GenMC → 可信 verdict”的最小闭环。
2. **Stage 2 — BuildAdapter**：自动复用项目真实编译配置，消除手工传 `-I/-D/cflags` 的项目知识。
3. **Stage 3 — Concurrency Discovery**：给定一个目标函数，自动找出它可能与哪些函数并行执行，以及它们共享什么状态、如何冲突。
4. **Stage 4 — Capsule Builder**：针对一个并发候选场景，自动恢复真正需要参与验证的真实源码依赖闭包。
5. **Stage 5 — Environment Boundary**：明确区分真实源码、GenMC runtime 和环境抽象，禁止隐式 stub，并让所有抽象可追踪。
6. **Stage 6 — jemalloc Evaluation**：用同一套框架系统验证 jemalloc 的多类真实并发协议、真实 bug 和 mutation。
7. **Stage 7 — Generalization & Automation**：迁移到其他并发库，并重新引入 SVF/MHP/LLM 去自动发现和生成 scenario，而不是决定最终 verdict。

---

# 总体目标

短期目标不是“自动验证任意并发程序的一切性质”，而是建立一条可信、可迁移的真实源码并发验证链：

```text
C/C++ 并发库
    ↓
真实构建信息恢复
    ↓
目标函数并发关系发现
    ↓
并发 scenario
    ↓
真实源码依赖闭包
    ↓
显式环境抽象
    ↓
LLVM bitcode
    ↓
GenMC
    ↓
可信 verdict
```

最终希望达到：

> 对于使用 pthread / C11 atomics、能够编译到 LLVM bitcode 的 C/C++ 并发库，只需要新增 scenario、harness 和必要的显式 environment adapter，而不需要修改 FM-Agent concurrency 核心代码。

---

# Stage 1 — Trust Core

## 目标

首先解决最基础的问题：

> 什么样的证据，才有资格说明真实源码存在或者不存在并发问题？

这一阶段不追求自动化，而是先建立不可绕过的可信结果语义。

## 核心结果类型

统一定义四种 verdict：

```text
BOUNDED_SAFE
SOURCE_VIOLATION
INCONCLUSIVE
MODEL_ONLY
```

### `BOUNDED_SAFE`

真实源码经过 LLVM bitcode + GenMC 检查，在当前 scenario 和 bound 下没有发现反例。

注意：

```text
BOUNDED_SAFE != 程序绝对正确
```

它只表示：

> 当前有界验证范围内没有发现错误。

### `SOURCE_VIOLATION`

GenMC 在真实源码组成的 bitcode 中找到了可达反例。

只有这种情况，才能形成源码级 bug 证据。

### `INCONCLUSIVE`

当前证据不足以产生可信结论。

例如：

```text
clang 编译失败
llvm-link 失败
存在 unresolved project symbol
GenMC timeout
GenMC 输出无法识别
工具缺失
```

原则：

> 不知道就返回 INCONCLUSIVE，不能为了得到结果而静默 stub 或猜测。

### `MODEL_ONLY`

只验证了：

```text
LLM 模型
Protocol IR
人工简化模型
```

即使模型中发现 violation，也不能升级成源码 bug。

核心不变量：

```text
MODEL_ONLY + violation
    !=>
SOURCE_VIOLATION
```

## 本阶段实现

当前已经完成：

```text
真实 C 源码
    ↓
clang -emit-llvm
    ↓
LLVM bitcode
    ↓
llvm-link
    ↓
检查 unresolved symbol
    ↓
GenMC
    ↓
Trust Core
    ↓
最终 verdict
```

同时已有：

```text
safe atomic counter
    → BOUNDED_SAFE

broken load + store counter
    → SOURCE_VIOLATION
```

本地真实 GenMC 集成测试已经通过。

## 验收标准

必须满足：

```text
真实源码 + SAFE
→ BOUNDED_SAFE

真实源码 + violation
→ SOURCE_VIOLATION

真实源码未闭合
→ INCONCLUSIVE

model + violation
→ MODEL_ONLY
```

并且任何其他模块都不能绕开这个 Trust Core 直接产生源码 verdict。

---

# Stage 2 — BuildAdapter

## 目标

解决：

> 一个真实项目中的 `.c/.cpp` 文件，到底应该怎样编译？

当前 Stage 1 仍然需要人工传：

```text
-I...
-D...
-std=...
其他 compiler flags
```

这实际上包含了大量项目知识，因此还不通用。

Stage 2 要做到：

> 只给项目和源文件，工具自动恢复真实构建配置。

## 核心输入

优先支持：

```text
compile_commands.json
```

例如：

```json
{
  "directory": "/project/build",
  "file": "/project/src/foo.c",
  "arguments": [
    "clang",
    "-I...",
    "-D...",
    "-std=gnu11",
    "-c",
    "foo.c",
    "-o",
    "foo.o"
  ]
}
```

## 核心做法

不要只提取：

```text
-I
-D
-std
```

而是尽量重放原始 compilation command。

只做必要修改：

```text
原 compiler
→ clang / clang++

-c 保留
-o 替换为 .bc 输出
加入 -emit-llvm
```

即：

```text
真实构建命令
    ↓
最小变换
    ↓
LLVM bitcode 编译命令
```

## 重要原则

禁止项目特判：

```python
if project == "jemalloc":
    ...
```

禁止：

```text
自动补 jemalloc 私有宏
自动猜 generated-header workaround
```

如果项目构建信息无法恢复：

```text
→ INCONCLUSIVE
```

而不是硬凑一个能编译的环境。

## 输出

提供类似接口：

```python
command = build_adapter.command_for(source_file)
bc = build_adapter.compile_to_bitcode(source_file)
```

同时记录：

```text
原始 compile command
变换后的 LLVM command
working directory
compiler
完整 flags
```

## 验收标准

拿 jemalloc 测试时，用户不再需要提供：

```text
-Ithird/jemalloc/include
-DJEMALLOC_NO_PRIVATE_NAMESPACE
```

这些信息必须从真实构建系统自动恢复。

---

# Stage 3 — Concurrency Discovery

## 目标

回答：

> 给定一个目标函数，它可能和哪些函数并行执行？

例如输入：

```text
arena_migrate
```

输出不能只是简单函数名，而应该是：

```text
arena_migrate
可能并发于 arena_decay

原因：
Thread A → ... → arena_migrate
Thread B → ... → arena_decay

共享状态：
arena->nthreads

访问：
arena_migrate: write
arena_decay: read
```

## Step 3.1 — 线程入口发现

识别：

```text
pthread_create
thrd_create
C++ std::thread
其他已支持线程创建 API
```

恢复 thread root。

例如：

```text
main/application thread
    ↓
foo
    ↓
arena_migrate

background thread
    ↓
background_thread_entry
    ↓
arena_decay
```

## Step 3.2 — 线程可达函数集合

对每个 thread root 建立 call graph reachability：

```text
Reach(T1)
Reach(T2)
...
```

如果两个线程生命周期重叠，则它们各自 reachable 的函数存在潜在 MHP 关系。

## Step 3.3 — 生命周期约束

利用：

```text
spawn
join
thread exit
barrier
```

删除不可能同时执行的函数对。

例如：

```text
pthread_create(worker)
pthread_join(worker)
cleanup()
```

那么：

```text
MHP(worker, cleanup) = false
```

## Step 3.4 — Shared-state filtering

只知道：

```text
A || B
```

还不够。

需要进一步要求：

```text
A 和 B 访问同一个共享对象
```

并优先保留至少一方写的情况：

\[
Candidate(f,g)
=
MHP(f,g)
\land Shared(f,g)
\land (Write_f \lor Write_g)
\]

## Step 3.5 — 输出并发交互候选

最终数据结构应包含：

```json
{
  "target": "arena_migrate",
  "peer": "arena_decay",
  "mhp": true,
  "target_thread_root": "...",
  "peer_thread_root": "...",
  "shared_objects": [
    {
      "object": "arena->nthreads",
      "target_access": "write",
      "peer_access": "read"
    }
  ],
  "score": 0.91
}
```

## 技术路线

第一版：

```text
LLVM Call Graph
+
pthread create/join 分析
+
global/shared object analysis
+
简单 pointer/alias analysis
```

后续再使用 SVF 提升：

```text
function pointer resolution
points-to
alias
MHP precision
```

## 重要原则

这一阶段是 discovery，因此应该偏向：

```text
over-approximation
```

允许一定假阳性。

因为：

```text
假阳性
→ 后面多检查一个无用 scenario
```

而：

```text
假阴性
→ 真实并发关系永远不会进入验证
```

## 验收标准

给定 jemalloc 中一个函数，可以输出：

```text
可能并发的 peer
线程来源
共享对象
访问类型
生命周期依据
ranking
```

而不仅仅是一堆无上下文的 MHP pair。

---

# Stage 4 — Capsule Builder

## 目标

回答：

> 已经知道要验证 `A || B`，到底需要把哪些真实源码带入 GenMC？

这是整个项目最核心的技术阶段之一。

## 当前问题

如果人工写：

```bash
--src arena.c arenas_management.c foo.c ...
```

那么源文件集合本身就是人工知识。

真正通用的工具应该自动恢复。

## 核心方法：Symbol-driven Closure

从 harness 开始。

例如 harness 需要：

```text
arena_migrate
arena_decay
```

首先编译 harness：

```text
harness.bc
```

检查 unresolved：

```text
arena_migrate
arena_decay
```

建立项目级索引：

```text
symbol → bitcode module
```

例如：

```text
arena_migrate
→ arenas_management.bc

arena_nthreads_inc
→ arena.bc
```

然后迭代：

```text
link
↓
find unresolved project symbols
↓
find provider bitcode
↓
add provider
↓
re-link
```

直到 fixed point。

## Reachability / DCE

如果直接加入一个完整 `.c` 文件，里面可能还有大量不相关函数。

因此需要：

```text
link
↓
internalize
↓
global DCE
↓
重新检查 unresolved
```

尽量只保留：

```text
从 harness 真正 reachable 的代码
```

避免 closure 无限制扩张。

## Provenance

每个被加入的 symbol 都应该知道来源：

```json
{
  "symbol": "arena_nthreads_inc",
  "source": "src/arena.c",
  "kind": "real_source"
}
```

最终验证结果能够回答：

```text
到底用了哪些真实源码？
为什么它们被加入？
哪个 symbol 来自哪个文件？
```

## 验收标准

以 `arena_migrate` 为例：

输入只能有：

```text
project
scenario/harness
```

不能人工指定：

```text
arenas_management.c
arena.c
```

工具必须自己找到真实依赖。

并且删除之前类似：

```text
real_nthreads.c
```

这种复制出来的 helper fixture。

---

# Stage 5 — Environment Boundary

## 目标

明确：

> 哪些代码必须来自真实项目，哪些可以作为验证环境抽象？

大型并发库不可能把整个 OS/runtime 全部放进 GenMC。

因此 abstraction 本身不是问题，问题是必须显式。

## 三类 symbol

最终 unresolved symbol 分成：

### A. GenMC runtime

例如：

```text
__VERIFIER_thread_create
__VERIFIER_thread_join
__VERIFIER_assert_fail
```

由 GenMC/runtime 提供。

### B. Project-defined symbol

如果项目源码中存在定义：

```text
必须自动加入真实源码 closure
```

不能 stub。

### C. External environment

例如：

```text
clock_gettime
madvise
syscall
OS-specific primitive
```

如果 scenario 没有显式声明处理方式：

```text
→ INCONCLUSIVE
```

## 禁止 auto-stub

旧式做法：

```text
undefined function
→ 自动生成空函数
```

必须完全禁止。

因为：

```text
验证成功
```

可能只是因为关键逻辑被空实现。

## 显式 abstraction

scenario 可以写：

```yaml
abstractions:
  - symbol: arena_decay
    file: abstractions/arena_decay.c
    reason: >
      Preserve whether decay is triggered while
      excluding purge implementation.
```

关键是：

```text
谁被抽象
为什么抽象
抽象实现是什么
```

必须全部进入最终 manifest。

## Verification Manifest

每次验证生成：

```json
{
  "scenario": "arena_migrate",
  "verdict": "BOUNDED_SAFE",
  "real_sources": [
    "src/arenas_management.c",
    "src/arena.c"
  ],
  "real_symbols": [
    "arena_migrate",
    "arena_nthreads_inc",
    "arena_nthreads_dec"
  ],
  "abstractions": [
    {
      "symbol": "arena_decay",
      "reason": "..."
    }
  ],
  "unresolved": [],
  "genmc": {
    "memory_model": "rc11",
    "executions": 24
  }
}
```

## 验收标准

必须保证：

```text
silent skipped source = 0
implicit stub = 0
undeclared abstraction = 0
```

否则：

```text
→ INCONCLUSIVE
```

---

# Stage 6 — jemalloc Evaluation

## 目标

前面 5 个阶段解决“工具能不能可信运行”。

这一阶段集中回答：

> 它对真实 jemalloc 到底有没有用？

至少选择三类不同并发模式。

---

## Case A — Arena Migration

覆盖：

```text
arena membership accounting
nthreads inc/dec
tsd reassociation
decay decision
```

已有 mutation：

```text
drop arena_nthreads_inc
drop arena_nthreads_dec
non-atomic counter
```

目标：

```text
baseline
→ BOUNDED_SAFE

bug mutation
→ SOURCE_VIOLATION
```

更重要的是：

```text
所有真实源码依赖自动恢复
```

---

## Case B — Arena Publication

目标场景：

```text
arena 发布
+
对象初始化
+
release/acquire
```

典型问题：

```c
arena_set(ind, arena);
arena->ind = ind;
```

发布发生在初始化完成之前。

理想实验：

```text
buggy revision
→ SOURCE_VIOLATION

fixed revision
→ BOUNDED_SAFE
```

这是比人工 mutation 更有说服力的真实 bug case。

---

## Case C — MPSC / Lock-free Queue

覆盖：

```text
CAS
release/acquire
multi-producer
queue ordering
lock-free synchronization
```

它和 migration/publication 属于完全不同类型的并发协议。

---

## Mutation Benchmark

围绕三个场景生成 mutation：

```text
remove atomic
weaken acquire
weaken release
remove RMW
swap operation order
drop accounting update
```

统计：

```text
mutants killed
equivalent mutants
timeouts
inconclusive
```

## 评估指标

至少包括：

```text
真实 bug 检出数
mutation kill rate
每个 capsule 的真实函数数量
abstraction 数量
GenMC executions
验证时间
INCONCLUSIVE 比例
手工 scenario 工作量
```

## 验收标准

jemalloc 至少满足：

```text
3 类真实并发协议
≥ 1 个真实 bug
多种 mutation
全部走同一核心框架
无 jemalloc-specific verifier hack
```

---

# Stage 7 — Generalization & Automation

## 目标

最后回答两个问题：

1. 这个工具是不是只适用于 jemalloc？
2. scenario 能不能自动生成？

---

## Step 7.1 — 第二个并发库

选择和 jemalloc 风格明显不同的库。

例如：

```text
userspace-rcu
```

它主要覆盖：

```text
publication
grace period
memory reclamation
lock-free synchronization
```

要求：

```text
不修改 concurrency 核心代码
```

只新增：

```text
scenario
harness
显式 environment abstraction
```

就可以运行。

做到这里才能比较有底气地称为：

```text
generic concurrent-library verification framework
```

---

## Step 7.2 — 自动发现 scenario

此时才重新引入：

```text
SVF
MHP
shared-state analysis
atomic event extraction
LLM
```

它们只属于 Discovery Layer。

负责：

```text
大型代码库
    ↓
候选线程关系
    ↓
候选共享对象
    ↓
候选函数 pair
    ↓
候选 invariant
    ↓
scenario candidate
```

---

## LLM 的最终角色

LLM 可以帮助：

```text
理解 API
寻找初始化方式
生成 harness candidate
提出 invariant
选择 bounds
解释 counterexample
```

但是不能：

```text
直接决定源码正确或错误
```

最终关系必须是：

```text
LLM proposes
    ↓
RealSourceRunner verifies
    ↓
Trust Core decides verdict
```

---

# 最终架构

整个系统最终分成两层。

```text
                Discovery Layer
┌─────────────────────────────────────┐
│ Call Graph / MHP / SVF / LLM        │
│ Shared State / Ranking              │
│                                     │
│ 回答：哪些并发场景值得验证？              │
└──────────────────┬──────────────────┘
                   │ scenario
                   ↓
              Verification Layer
┌─────────────────────────────────────┐
│ BuildAdapter                        │
│ Capsule Builder                     │
│ Environment Boundary                │
│ LLVM Bitcode                        │
│ GenMC                               │
│ Trust Core                          │
│                                     │
│ 回答：真实源码在该场景下是否存在反例？       │
└──────────────────┬──────────────────┘
                   ↓
          BOUNDED_SAFE
          SOURCE_VIOLATION
          INCONCLUSIVE
```

`MODEL_ONLY` 只作为实验性模型检查结果保留，不进入源码结论链。

---

# 当前进度

截至目前：

```text
Stage 1
├── Verdict / Trust Core       ✅
├── Real-source LLVM path      ✅
├── GenMC backend              ✅
├── safe / buggy fixture       ✅
└── 本地真实 GenMC 集成测试      ✅

Stage 2
└── BuildAdapter               ⏳ 下一步

Stage 3
└── Concurrency Discovery      ⏳

Stage 4
└── Capsule Builder            ⏳

Stage 5
└── Environment Boundary       ⏳

Stage 6
└── jemalloc Evaluation        ⏳

Stage 7
└── Generalization/Automation  ⏳
```

---

# 推荐开发顺序

后续严格按照：

```text
Stage 2 BuildAdapter
    ↓
Stage 3 Concurrency Discovery
    ↓
Stage 4 Capsule Builder
    ↓
Stage 5 Environment Boundary
    ↓
Stage 6 jemalloc
    ↓
Stage 7 泛化和自动化
```

其中最关键的技术阶段是：

```text
Stage 3：找到“谁可能和谁并发”
Stage 4：恢复“这个并发场景需要哪些真实代码”
Stage 5：明确“真实代码和环境抽象的边界”
```

这三个阶段完成后，FM-Agent concurrency-v2 才真正从“能跑 GenMC 的脚本”变成“面向大型真实并发库的验证框架”。