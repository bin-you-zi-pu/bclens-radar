# 中文情绪语义分析：学术文献调研与 bclens / P0 改进建议

> 调研日期：2026-12-02  
> 调研对象：`bclens` 规则引擎、`bclens_web/` P0 争议雷达原型  
> 目标：回答一个具体问题——**当 P0 以词库/关键词为主时，中文情绪语义（反讽、引用、转述、语境依赖）到底能做到什么程度；学术界有哪些可复用的方法与结论；项目下一步应该改什么。**

---

## 0. 结论先行

### 0.1 文献给出的六条硬结论

1. **反讽不是“某个词”的属性，而是“字面评价—语境事实/预期”之间的关系。** 词表只能覆盖已经固化的反讽标记（“典/孝/急/赢麻了”），覆盖不了“优化真好，进游戏三分钟闪退两次”这种现场生成的反讽。[1][2][3]
2. **纯规则/模式方法在中文反讽上有明确天花板。** Ciron 论文直接指出：基于句式/词汇模式的方法“太粗或太窄”，召回受限于模式覆盖，不适合作为通用检测器。[1] 即使把反讽语言特征喂给监督模型，在 4,000 条平衡微博数据上 F1 也只有 **77.93%**[4]；换回真实约 11% 的反讽分布，精确率/召回还会更低。规则更适合做“先验 + 解释”，不适合单独兜底。
3. **监督式预训练模型是域内反讽检测的最强基线，但绝对水平并不高。** Ciron 上最好的 BERT 也只有约 **60.3% 准确率 / 加权 F1 0.572**（五级标注）；带 B 站上下文的新数据集上，SOTA 的 F1 也只有 **0.6942**。[1][5] 这说明任务本身很难，不是“换个模型就 90%”。
4. **上下文通常有用，但不是免费的午餐。** 对话/线程上下文在 Twitter/Reddit 上分别带来 **3.1/7.0** 个 F1 点的提升；但另一个 Reddit 实验中“只用当前回复、不给上下文”反而最好。[6][7][8] 关键是**选对上下文**（父评论、上一轮、整个线程、用户历史），而不是把整串对话一股脑塞进去。
5. **LLM 不是反讽检测的万能解。** SarcasmBench 在 6 个基准、11 个 LLM、8 个监督 PLM 上发现：**当前 LLM 在反讽/讽刺检测上整体仍不如监督式 PLM**；GPT-4 最好，但仍平均高出其他 LLM 14 个百分点；few-shot IO 优于 zero-shot 和 CoT，CoT 对反讽这种“整体、直觉”的任务反而不如 few-shot IO。[9] LLM 的优势在**少样本、可解释、当弱标注器/第二意见**，不是单独当裁判。
6. **标注本身很不稳，别追小分差。** Ciron 的 5 人标注 Fleiss κ 仅 **0.470**；CFMS 为 0.69，MCSD 为 0.74（确定性加权 0.79）。[1][10][11] 项目自己的 500 条标注人机 Cohen's Kappa 只有 **0.154**（见 [README.md](file:///D:/harness看这就行/01-bclens-评论情绪分析/bclens/README.md#L119-L123)）。在这种噪声下，小于约 4 个百分点、或小于约 0.05 宏 F1 的差异不能当作真实提升。

### 0.2 项目现状的三句话

- **规则层已经做得比“关键词”多**：有否定辖域、程度、人称、转折、构式、引号“提及/使用”区分、可选 BERT。但**这些能力仍然以单条文本为输入**，没有把评论树、父评论、视频主题、用户历史接进来。
- **P0 更窄**：`bclens_web/app.py` 只接收一段文本，235 条词目 + 7 条正则，分数主要由“语义标签 + 反讽分 + 类别加权”相加；没有上下文入口，也没有“语义不一致”检测。[12][13]
- **最关键的缺口不是词不够多，而是缺少“语义关系”层**：谁在评价什么、字面义与事实是否冲突、这句话是在引用还是在表态、回复是在赞同还是在阴阳。这些恰好是文献里反讽/语境研究的核心。

### 0.3 建议的路线（详见 §4）

| 阶段 | 时间 | 做什么 | 不做什么 |
|---|---|---|---|
| P0 立即 | 近期（零训练） | 上下文信封 API、褒奖×负面事实不一致检测、引用/转述归因、反问构式扩展、目标/立场抽取、不确定性输出 | 不训练模型、不引入 LLM、不破坏零依赖 |
| P1 中期 | 中期（可选模型） | 上下文感知的中文 PLM 微调（父评论/标题/目标拼接）、句对 NLI 特征、LLM 仅做低置信复核/弱标注 | 不把 LLM 当唯一裁判；不在 500 条上追小分 |
| P2 长期 | 持续 | 上下文评测集、标注规范与仲裁、数据飞轮、领域漂移监控、可选多模态 | 不做无法评测的“大而全” |

---

## 1. 调研范围与证据分级

### 1.1 检索范围

围绕四组关键词检索中英文文献与资源：

- 中文情感分析：`中文情感分析`、`Chinese sentiment analysis`、`weibo sentiment`、`SMP2020-EWECT`、`ChnSentiCorp`
- 反讽/讽刺：`中文反讽`、`中文讽刺检测`、`Chinese irony detection`、`Chinese sarcasm detection`、`Ciron`、`sarcasm benchmark`
- 语境：`context-aware sarcasm`、`conversation context`、`thread context`、`user history sarcasm`、`Bilibili comments`
- 隐式情感/立场：`隐式情感分析`、`implicit sentiment`、`affective stance`、`SMP2021-ECISA`

优先纳入 ACL Anthology、LREC、EMNLP、NAACL、IEEE、中文核心期刊与有公开数据的论文；arXiv 预印本仅作为“近期方向”，不作为唯一依据。

### 1.2 证据分级

| 级别 | 含义 | 本文用法 |
|---|---|---|
| A | 同行评议、有公开数据/可复现实验 | 作为主要结论依据 |
| B | 预印本、新数据集、结果尚未广泛复现 | 标注“近期工作/待复现”，只作方向参考 |
| C | 工程博客、二手总结 | 不用于支撑关键结论 |

> 说明：2026 年的部分预印本（SinaSarc、CFMS、CUE-Bench 等）时效很近、结论很有启发性，但本文把它们放在“方向”而不是“定论”位置。

---

## 2. 文献综述

### 2.1 中文情感分析的三代方法：词典 → 预训练模型 → LLM

#### （1）词典/特征时代：可解释，但覆盖和迁移都有限

早期中文情感分析主要依赖情感词典、否定词表、程度副词、表情符号和手工特征。它的优点是零训练、可解释、冷启动快；缺点是：

- 词典维护成本高、领域漂移快；
- 对隐式情感、反讽、引用/转述几乎无能为力；
- 否定、程度、转折的“辖域”很难用固定窗口处理。

中文隐式情感分析（SMP2021-ECISA）专门研究“没有显式情感词”的样本：微博短文本、主题跨度大、表达委婉。采用语言特征 + 预训练模型的工作在该评测上大约达到 **77–80 的准确率/F1**；融合句法/词性等语言学特征能带来提升，但提升幅度有限。[14][15] 这说明：**当文本里没有情感词时，词典方法的召回会急剧下降，必须依赖句法、事实和语境。**

#### （2）预训练模型时代：域内强，跨域弱

BERT/RoBERTa/ERNIE 类中文预训练模型在 ChnSentiCorp、weibo_senti_100k 等“干净、平衡”的评论集上常报告 90%+ 的准确率/F1（例如 ChnSentiCorp 上 CWSXLNet-BiGRU-Attention 报告 92.90 F1[25]）；但在真实社交媒体分布、反讽、隐式情感上会明显下降。原因有三：

- 这些基准的标签往往与情感词高度相关，模型容易学到“词袋捷径”；
- 真实评论的类别分布极不平衡（中性/无情绪占多数）；
- 跨平台、跨领域迁移时，领域词和社区规范都变了。

Ciron 的反讽实验是一个典型例子：即使 BERT 用了中文预训练，五级反讽标注上也只有约 **60.3% 准确率 / 加权 F1 0.572**，远低于普通情感分类的 90%。[1] 这不是模型“没训好”，而是任务定义本身更接近语用推理。

#### （3）LLM 时代：简单任务好用，复杂语用仍不稳

NAACL 2024 的 SentiEval 在 **13 个任务、26 个数据集**上系统评估 LLM：LLM 在简单情感分类上表现令人满意，但在需要深层语义理解的复杂任务、结构化情感信息（ABSA 等）上仍落后于领域内训练的小模型；不过在 few-shot 场景下 LLM 明显更强。[16]

SarcasmBench 进一步把“反讽/讽刺”单独拎出来：11 个 SOTA LLM、8 个监督 PLM、6 个基准，结论是 **LLM 整体仍不如监督 PLM**；GPT-4 最好；few-shot IO 最好，CoT 反而更差。[9]

中文轻量级 LLM 的评测则给出另一面：6–7B 的国产模型在中文情感任务上可以超过传统深度学习模型、接近 ChatGPT；经过提示词优化/微调后，用 **3.45% 的参数量达到 ChatGPT 95.2% 的性能**。[17] 这意味着：**如果要用 LLM，优先考虑可本地部署的小模型 + 任务微调/少样本提示，而不是默认调用最大 API。**

**小结：**

- 普通三分类情感：预训练模型/LLM 已经比较成熟，但不是本项目的主要痛点。
- 反讽、隐式情感、引用/转述、目标级立场：仍是难点，**单纯换更大模型不会自动解决**。
- 最稳的组合是：**规则先验 + 领域内监督模型 + 上下文 + 可解释输出**，而不是二选一。

---

### 2.2 反讽/讽刺：定义、语料、方法与上限

#### 2.2.1 定义：字面义与语境义的不一致

反讽的经典解释包括 Grice 的合作原则违反、Utsumi 的 implicit display theory、回声提及（echoic mention）等。工程上最有用的共同点是：

> **反讽 = 字面评价与语境中的事实/预期/说话人态度之间发生了反转或不一致。**

这带来一个直接推论：**只看目标文本，很多反讽在信息上是不足够的。** Ciron 的标注规范甚至专门设置了“证据不足”这一档（class 3），因为有些句子“看起来像反讽”，但缺少上下文，无法确认。[1]

#### 2.2.2 语料：从“模式筛选”到“无预设采样”，再到“带上下文”

| 语料 | 规模/语言 | 标注与特点 | 对项目的启示 |
|---|---|---|---|
| NTU Irony Corpus（Tang & Chen, 2014） | 1,005 条确认反讽，繁体中文 | 先用“程度副词+正向形容词”“很好”“可以再…一点”等模式筛选，再人工确认；**只有正例，没有负例** | 模式筛选会带来选择偏差；只能当“反讽表达库”，不能当分类训练集 |
| **Ciron**（Xiang et al., LREC 2020） | 8.7K 微博帖子，简体中文 | **无词/句式预设**采样；5 位标注者、5 级量表；反讽仅约 **11.1%**；Fleiss **κ=0.470** | 第一个可做机器学习的中文反讽基准；说明真实分布极不平衡、标注主观性强 |
| Bilibili 上下文讽刺数据集（Zhang et al., IEEE TCS 2025） | 大规模 B 站评论 + 上下文 | 据作者称为首个公开的“带上下文”大规模中文讽刺数据集；提出 retrospective reading；最高 **F1 0.6942** | 与 bclens 的场景最接近：评论树上下文确实有用，但 F1 仍不到 0.7 |
| CFMS（2026，预印本） | 2,796 图文对 | 中文多模态讽刺；三级标注（讽刺识别/目标/解释）；κ≈0.69 | 图文、表情包是下一步；解释标注可做可解释性 |
| MCSD（Interspeech 2025） | 10.57 小时中文脱口秀视频 | 多模态口语讽刺；Fleiss κ=0.74（确定性加权 0.79） | 语音/韵律/表情是另一条线；纯文本项目暂不涉及 |
| SinaSarc（2026，预印本）[26] | 20,000 条 | 评论内容、主题、评论层级、用户历史行为 | 用户长期语言风格是反讽检测的额外信号，但隐私与成本要权衡 |

**关键观察：**

- Ciron 的 **11.1% 反讽率** 说明真实社媒中反讽是少数类；任何“准确率”都必须和“多数类基线”一起看。
- Bilibili 数据集的 **0.6942 F1** 说明：即使有上下文、有监督模型，中文讽刺检测仍远未解决。
- 标注一致性 0.47–0.74 说明：**“是不是反讽”本身就有边界争议**，系统输出应该允许“不确定”。

#### 2.2.3 方法：规则/特征、监督 PLM、上下文、LLM

| 路线 | 代表工作 | 做法 | 结论/局限 |
|---|---|---|---|
| 规则/特征 | NTU 模式；Deng et al. 2015 的微博特征（情感词、谐音、重复标点、文本长度、“被”字句、情感不平衡）；中文反语特征分析[22] | 手工设计反讽线索 | 可解释、冷启动；**覆盖窄、迁移差**，Ciron 明确指出模式法不适合作为通用检测器[1] |
| 特征 + 神经 | ISR（2024）：卡方选择反讽语言特征 + Word2Vec + BiGRU + 注意力 | 在 4,000 条平衡微博数据（2,000 反讽 + 2,000 非反讽）上 **F1 77.93%**，高于 Bi-GRU-Attention 72.71%、Word2Vec+Bi-GRU 70.23%[4] | 特征仍有用，但**平衡数据集上的高分不能直接迁移到 11% 反讽率的真实分布** |
| 监督 PLM | Ciron 上的 BERT；BERT-GDPCNN-ATTN；RoBERTa/ERNIE 系 | 预训练 + 微调 | 域内最强；Ciron 五级仅约 60.3% 准确率；需要标注数据 |
| 上下文模型 | Ghosh et al. 2018；Dong et al. 2020；BERT+Bi-GRU 中文语境模型[23]；Bilibili retrospective reading | 父/上一轮/整个线程 + 注意力 | 上下文通常有效，但**要看平台与上下文类型**；Bilibili F1 0.6942 |
| LLM | SarcasmBench；GPT-4/Claude/ChatGPT | zero-shot / few-shot / CoT | **整体不如监督 PLM**；GPT-4 最好；few-shot IO > CoT；适合当弱标注器/第二意见[9] |

> 注意：SarcasmBench 的六个基准以英文为主，不能直接等同于中文结论；但“LLM 未必胜过领域内监督模型”“few-shot 比 CoT 更稳”这两点在中文近期工作中也反复出现。中文反讽的硬数字仍应以 Ciron、Bilibili 上下文数据集为准。

#### 2.2.4 五条可落地的结论

1. **把“反讽”从词表问题改成“关系”问题。** 最可靠的线索是“正向评价 + 负面事实/后果/预期落空”的同现，而不是某个褒义词本身。
2. **词表仍然有用，但只负责“已固化的反讽标记”。** 例如“典/孝/急/赢麻了/感恩/建议/绝活”；它们应作为**先验**，不是唯一证据。
3. **规则的反讽覆盖有很大上限，通常只能覆盖已固化的典型模板。** 不要用“再加 100 个词”去追求全覆盖；应把资源投入到“不一致检测 + 上下文 + 监督模型”。
4. **反讽分与情感标签必须解耦后再耦合。** 先输出 `P(irony)`，再决定是否翻转、翻转多少；不要在同一个分数里混着算。项目当前存在“反讽 0.6 但标签仍是正面”“反讽 0.85 但标签仍是中性”的不一致，就是耦合方式的问题。[18]
5. **允许“不确定”。** Ciron 的 class 3、SarcasmBench 的 LLM 低置信现象都说明：对证据不足的样本，输出 `uncertain` 比强行判正/负更诚实，也更适合下游风控。

---

### 2.3 语境：什么语境有效，什么时候反而有害

#### 2.3.1 学术证据

| 工作 | 语境类型 | 主要结论 |
|---|---|---|
| Ghosh, Fabbri & Muresan, *Computational Linguistics* 2018 | 上一轮/下一轮/两者 | 带句子级注意力的 LSTM 和条件 LSTM 优于“只看当前句”；注意力能定位触发反讽的上下文片段[6] |
| Dong, Li & Choi, FigLang 2020 | 整个对话线程 | 线程上下文模型比基线提升 **3.1%（Twitter）/ 7.0%（Reddit）**，F1 达 **79.0 / 75.0**，在 36 支参赛队中名列前茅[7] |
| Baruah et al., FigLang 2020 | 0/1/2/3 轮/全部 | Twitter 上“当前回复 + 最后一轮”最好；**Reddit 上“只用回复、不给上下文”最好**；BERT F1 0.743（Twitter）/ 0.658（Reddit）[8] |
| Wallace, Choe & Charniak, ACL 2015 | 用户社区、实体、情感 | 利用用户社区/实体等上下文，召回中位数提升近 **4 个百分点**，精度中位数只降约 1 个百分点[19] |
| Bilibili 上下文数据集, IEEE TCS 2025 | B 站评论 + 上下文 | “回看式阅读”利用上下文，F1 0.6942，显著优于只看目标文本的 SOTA[5] |
| CUE-Bench, EMNLP 2026（预印本） | 多场景中文话语 | 显式/隐式情感立场矩阵；加入 Affective Stance 后细粒度情绪 +3.1pp、语用意图 +8.1pp[20] |

#### 2.3.2 关键结论

- **上下文不是越多越好。** Reddit 的反例说明：无关/噪声上下文会伤害模型；必须做“上下文选择”。
- **对本项目最值得接的是三层：**
  1. **父评论/被回复文本**（B 站楼中楼天然有 `parent`/`root`，现在只用于统计层级）；
  2. **视频标题/简介/分区**（决定“预期”是什么）；
  3. **同线程的前后文**（谁先挑衅、谁在反讽、谁在附和）。
- **用户历史是加分项，不是必需项。** SinaSarc 等工作说明用户长期语言风格有助于反讽，但涉及隐私、冷启动和成本；P0 不建议先做。
- **上下文要可消融。** 每次加一种上下文，都要报告“无上下文 vs 父评论 vs 全线程”的对比；否则无法知道收益来自哪里。
- **“被评论对象”本身也是上下文。** FanChuan 发现戏仿/反讽语境下情感分类会显著下降，而把“被评论对象”作为上下文能提升戏仿检测[24]；这支持把“目标/对象”纳入 P0 的上下文信封。

---

### 2.4 隐式情感与立场：比“正/负/中”更合适的输出

中文隐式情感分析（SMP2021-ECISA）研究的是“没有显式情感词”的样本；相关工作总结出：**仅靠情感词典几乎失效，需要句法、语义、事实和语境**；语言特征 + 预训练模型在该评测上约 77–80 的准确率/F1。[14][15]

CUE-Bench 则把“显式表达”和“隐式倾向”拆成矩阵，定义 9 种情感立场（如“字面正面/实际负面”“字面中性/实际支持”等），并同时标注语用意图和细粒度情绪。它的结论是：**把“立场”作为中间变量，能显著提升意图识别**。[20]

这对 bclens 的启示很直接：

- 不要只输出 `pos/neg/neu`；至少输出：
  - `literal_polarity`（字面极性）
  - `speaker_stance`（说话人真实立场）
  - `irony`（反讽概率）
  - `target`（评价对象）
  - `uncertainty`（不确定性）
- “字面正面、实际负面”正是 P0 最需要的一类；把它显式建模，比在词表里加词更有效。

---

### 2.5 评测与标注：为什么“70%”可能没有意义

学术文献里有几个反复出现的坑，项目已经踩到或即将踩到：

1. **类别不平衡。** Ciron 真实反讽率约 11.1%；如果全判“非反讽”，准确率就有 88.9%。因此必须报告**宏 F1、负面/反讽类的召回、PR-AUC**，不能只看 accuracy。
2. **平衡数据集会高估性能。** ISR 在 2,000+2,000 的平衡集上 F1 77.93%，但真实分布下反讽只占 11%，精确率/召回会完全不同。[4]
3. **标注一致性有限。** Ciron κ=0.470，CFMS 0.69，MCSD 0.74；项目 500 条标注的人机 κ 仅 0.154。**小于约 4pp 的准确率差异、小于约 0.05 的宏 F1 差异都在噪声内。**[1][10][11][21]
4. **随机切分会泄漏。** 同一线程/同一视频/同一用户的评论高度相关；必须按**线程或视频分组切分**，否则测试集分数会虚高。
5. **只报总体指标会掩盖现象级错误。** 应分别报告：反讽、引用/转述、反问、目标归属、转折、否定等子集的表现。
6. **校准比排序更重要。** 如果下游要用阈值做风控/折叠，必须报告 ECE、可靠性曲线，以及“弃权”后的覆盖率-风险曲线。

---

## 3. 项目现状对照

### 3.1 现有能力盘点

#### 3.1.1 规则引擎（`bclens/nlp/sentiment.py`）

已经实现、且值得保留的能力：

- 词典命中 + 否定辖域 + 程度副词 + 后置补语 + 人称视角（我/你）+ 转折重心 + 重复衰减 + 表情/颜文字/笑声信号；
- 评价构式层（`constructions.py`），覆盖“就这”“这也叫”“什么破”“行吧”“呵呵”“怕不是”等约 30 条构式；
- 引号“提及 vs 使用”区分：引号内的命中不计分（[sentiment.py](file:///D:/harness看这就行/01-bclens-评论情绪分析/bclens/bclens/nlp/sentiment.py#L580-L593)）；
- 反讽词 + 反讽构式 + NTU/Ciron 启发的“褒义 + 负面语境”规则（[sentiment.py](file:///D:/harness看这就行/01-bclens-评论情绪分析/bclens/bclens/nlp/sentiment.py#L911-L976)）；
- 可选 BERT 融合（`ml/bert_classifier.py`、`ml/hybrid.py`），缺依赖时自动退回纯规则。

规模：内置黑话库 **2173 词目 / 6652 写法**，含 **126 条反讽标记词**，另加 **305 条评论口语评价词**（[README.md](file:///D:/harness看这就行/01-bclens-评论情绪分析/bclens/README.md#L31-L38)）。

#### 3.1.2 P0 争议雷达（`bclens_web/app.py`）

- 词表：**235 条词目 + 7 条正则**（统计自 `data/trigger_lexicon.json`）；其中反讽类 45 条、身份标签 44 条、反问句式 37 条、人身攻击 30 条、引战行为 30 条、表情 29 条、群体泛化 20 条；
- 分类：`aggression / identity / irony / rhetoric / generalization / meta / emoji / structure`；
- 打分：`semantic`（由引擎标签和归一化分映射）+ `irony * 14` + 各类别加权和 + 少量组合加分（[app.py](file:///D:/harness看这就行/01-bclens-评论情绪分析/bclens_web/app.py#L249-L285)）；
- 输入：`analyze_text(text)` 只接收一段文本（[app.py](file:///D:/harness看这就行/01-bclens-评论情绪分析/bclens_web/app.py#L382-L500)）。

#### 3.1.3 评测现状

500 条人工标注、折外预测下的结果（[README.md](file:///D:/harness看这就行/01-bclens-评论情绪分析/bclens/README.md#L126-L135)）：

| 策略 | 准确率 | 宏 F1 | 负面召回 |
|---|---:|---:|---:|
| 多数类基线 | 66.2% | — | — |
| `rule` | 70.0% | 0.523 | 21.6% |
| `bert` | 68.4% | 0.517 | 27.0% |
| `by_class` | 66.0% | 0.543 | 37.8% |

这组数字的正确读法是：**规则在总体准确率上略高于多数类基线，但负面召回只有 21.6%，反讽/隐式负面的漏检是主要矛盾。** 同时，500 条标注的 bootstrap 置信区间约为 ±4.1pp，人机 κ=0.154，说明评测本身噪声很大。

---

### 3.2 结构性缺口（G1–G6）

#### G1｜上下文缺席：所有判定都是“单条文本”

- `SentimentEngine.analyze_comments()` 逐条调用 `analyze(comment.content)`，没有把 `parent`/`root`/`mid`/视频标题传进去（[sentiment.py](file:///D:/harness看这就行/01-bclens-评论情绪分析/bclens/bclens/nlp/sentiment.py#L1017-L1030)）。
- 聚合层只把 `parent` 用于“一级/楼中楼”统计，不参与情绪判定（[aggregate.py](file:///D:/harness看这就行/01-bclens-评论情绪分析/bclens/bclens/analysis/aggregate.py#L92-L99)）。
- `Comment` 模型其实已经有 `root`、`parent`、`mid`、`bvid` 等字段（[models.py](file:///D:/harness看这就行/01-bclens-评论情绪分析/bclens/bclens/models.py#L102-L119)），数据在手，但没有用于语义。
- P0 的 `analyze_text(text)` 更是完全没有上下文参数。

**后果：** “真棒”在差评楼里会被判正面；“UP主说「太强了」”无法知道是赞同还是嘲讽；“谢谢啊，我手机烫得能煎蛋”无法把“烫”与“谢谢”关联起来。

#### G2｜反讽仍以“词/构式”为主，缺“不一致”检测

当前反讽路径主要是：

- 词库中 `irony=True` 的词；
- 少量硬编码触发片段（`你敢/亏你/你以为/是你` 等）；
- `rhet_soft`（`真好/真棒/不愧是`）+ 问号或 `strong_neg` 才触发；
- `可以再X` 构式。

问题在于 `strong_neg` 是**有限词表**（挂/崩/断/坏/炸/封/烂/糟/难吃/难用/失望……），没有覆盖“闪退、掉帧、发热、耗电、卡死、回档、补偿、排队、涨价、穿模、和谐、阉割、逼氪、退环境、数值膨胀”等真实负面事实（[sentiment.py](file:///D:/harness看这就行/01-bclens-评论情绪分析/bclens/bclens/nlp/sentiment.py#L951-L955)）。因此“优化做得真好，进游戏三分钟闪退两次”被判正面。

更关键的是：**反讽分没有稳定地影响标签**。`绝活` 命中反讽词后 `irony_score=0.60`，但归一化分仍为正，标签仍是正面；“建议”`irony_score=0.85`，标签仍是中性。这是因为 `irony_score` 只在 `praise_neg` 触发时才压 `normalized`（[sentiment.py](file:///D:/harness看这就行/01-bclens-评论情绪分析/bclens/bclens/nlp/sentiment.py#L969-L976)）。

#### G3｜“提及/使用/转述”只做了“归零”，没有做“归因”

引号内的命中被直接设为 `contribution=0.0`（[sentiment.py](file:///D:/harness看这就行/01-bclens-评论情绪分析/bclens/bclens/nlp/sentiment.py#L580-L593)）。这在“我还知道‘闭嘴’”这类场景是对的；但在以下场景会丢掉说话人的态度：

- `UP主说「这游戏太强了」，我信了` → 引号内归零，剩下的“我信了”没有极性，整句中性；
- `看到有人说「太强了」，笑死` → 引号内归零，“笑死”被当成正面/反讽词，整句仍偏正面；
- `官方公告说「已修复」，你信吗` → 引号内归零，无法表达“不信”。

学术上这是 **mention（提及）vs use（使用）** 的区分；正确做法是：**保留被引用内容的极性，但把它归因给“被引用者”，再用引号外的立场标记判断说话人态度。** 不是简单清零。

#### G4｜目标/立场缺席：不知道“在评价谁”

当前只有“我/你”的人称视角翻转（`_perspective`），没有：

- 评价对象（游戏/策划/运营/数值/剧情/美术/角色/UP主/层主/其他评论者）；
- 回复关系（赞同/反对/嘲讽/补充）；
- 多目标拆分（“画质很好，就是优化太差”需要分别归因）。

实测 `你说得对，但我不认同` 被判 **正面 +0.217**，其中 `不认同` 计为 **+0.48**，说明否定/词条极性在“态度-认同”类词上仍有缺口。这类错误不是靠加一个反讽词能修的，需要**目标级立场建模**。

#### G5｜评测缺“语境/反讽”维度

现有 500 条标注主要是单文本三分类；没有：

- 父评论/线程上下文；
- 反讽子集的金标与 F1；
- 引用/转述子集；
- 目标/立场标注；
- 校准与弃权指标；
- 按线程/视频分组切分。

因此，即使规则在总体准确率上“看起来还行”，也无法回答“反讽到底改善了多少”。

#### G6｜输出 schema 太窄

P0 输出 `controversy.score + sentiment.label + signals`；引擎输出 `label/normalized/irony_score`。两者都没有显式的：

- `literal_polarity` vs `speaker_stance`
- `target`
- `uncertainty`
- `context_used`
- `reported` / `quoted` 标记

这会让下游（报告、折叠、审核）无法区分“真的正面”和“字面正面、实际反讽”。

---

### 3.3 现状实测：16 条探针

用当前 `SentimentEngine().analyze()` 直接跑（脚本见附录），结果如下（`norm` 为归一化分，`irony` 为反讽分）：

| # | 类型 | 文本 | 标签 | norm | irony | 判断 |
|---|---|---|---:|---:|---:|---|
| 1 | 转述+反讽 | UP主说「这游戏太强了」，我信了 | neu | 0.000 | 0.00 | ❌ 引号归零后无态度 |
| 2 | 引用+嘲笑 | 看到有人说「太强了」，笑死 | pos | +0.136 | 0.60 | ❌ 应是嘲讽/负面 |
| 3 | 褒奖+负面事实 | 优化做得真好，进游戏三分钟闪退两次 | pos | +0.265 | 0.00 | ❌ 典型反讽漏检 |
| 4 | 反讽致谢+后果 | 谢谢啊，我手机烫得能煎蛋 | pos | +0.093 | 0.00 | ❌ 后果未被识别 |
| 5 | 反问构式变体 | 这也能叫优化？ | neu | 0.000 | 0.00 | ❌ “这也能叫”未覆盖 |
| 6 | 脱离语境 | 真棒 | pos | +0.307 | 0.00 | ⚠️ 单文本合理，语境下可能反讽 |
| 7 | 反讽“人才” | 这数值策划真是个人才 | neu | 0.000 | 0.00 | ❌ “人才”未收录 |
| 8 | 反讽“绝活” | 这波改动，我愿称之为绝活 | pos | +0.215 | 0.60 | ❌ 反讽分与标签不一致 |
| 9 | 反讽“建议” | 建议策划自己来玩一局 | neu | -0.101 | 0.85 | ❌ 反讽分高但未翻转 |
| 10 | 立场转折 | 你说得对，但我不认同 | pos | +0.217 | 0.60 | ❌ “不认同”计为正 |
| 11 | 反问+嘲讽 | 笑死，这也叫剧情？ | neg | -0.142 | 0.85 | ✅ 方向对，但强度偏低 |
| 12 | 将信将疑反问 | 不是，你们真的觉得这很好玩吗 | pos | +0.119 | 0.00 | ❌ 反问/不信未识别 |
| 13 | 先扬后抑 | 画质很好，就是优化太差了 | neg | -0.206 | 0.00 | ✅ |
| 14 | 先抑后扬 | 虽然贵，但是值 | pos | +0.314 | 0.00 | ✅ |
| 15 | 自称破防 | 我破防了，剧情太感人了 | pos | +0.311 | 0.00 | ✅ |
| 16 | 他指破防 | 你破防了吧，这么急 | neg | -0.372 | 0.85 | ✅ |

P0 的 `analyze_text()` 在同一批样本上的争议分：

| 文本 | score | level | 引擎标签 | 问题 |
|---|---:|---|---|---|
| UP主说「这游戏太强了」，我信了 | 3 | 低 | 中性 | 反讽/转述未识别 |
| 优化做得真好，进游戏三分钟闪退两次 | 2 | 低 | 正面 | 典型反讽漏检 |
| 谢谢啊，我手机烫得能煎蛋 | 2 | 低 | 正面 | 反讽漏检 |
| 这也能叫优化？ | 3 | 低 | 中性 | 反问构式变体漏检 |
| 这数值策划真是个人才 | 3 | 低 | 中性 | 反讽词漏检 |
| 你说得对，但我不认同 | 2 | 低 | 正面 | 立场/否定错误 |
| 笑死，这也叫剧情？ | 34 | 关注 | 负面 | 唯一被识别出的一类 |

**结论：** 规则引擎在“显式构式、转折、人称”上表现不错；但在**语义反讽、引用/转述、反问变体、目标级立场**上系统性失效。P0 自身词表只有 235 条词目加上 7 条正则，语义判断主要借用规则引擎，因此失效更明显：多条明确阴阳怪气的评论只得到 2–3 分（低风险）。

---

## 4. 改进建议

### 4.1 设计原则

1. **规则负责“可解释的先验”，模型负责“语义泛化”，上下文负责“消歧”。** 三者不是替代关系。
2. **先改输出 schema，再改算法。** 如果输出仍然只有 `pos/neg/neu`，任何上下文和反讽改进都会被压扁。
3. **反讽分与极性解耦。** 先估 `P(irony)`，再决定是否翻转；允许 `uncertain`。
4. **每个改动都要有可消融的评测。** 没有“无上下文 vs 有上下文”的对比，就不要声称上下文有效。
5. **不要在 500 条标注上追小于 4pp 的提升。** 优先做能显著改变错误结构的事。

### 4.2 P0 立即：近期，零训练、零新依赖

#### A. 上下文信封 API（最高优先级）

给引擎和 P0 都加一个**可选的上下文参数**，不破坏现有单文本调用：

```python
from dataclasses import dataclass, field
from typing import List, Optional

@dataclass
class CommentContext:
    parent_text: Optional[str] = None      # 被回复的评论
    root_text: Optional[str] = None        # 根评论（整楼主题）
    thread_texts: List[str] = field(default_factory=list)  # 同线程前后文
    video_title: Optional[str] = None      # 视频标题/主题
    reply_to_user: Optional[str] = None    # 回复对象
    user_history: List[str] = field(default_factory=list)  # 可选，P1 再做

def analyze(self, text: str, context: Optional[CommentContext] = None, **kwargs):
    ...
```

P0 的 HTTP 接口保持 `{"text": "..."}` 兼容，同时接受：

```json
{
  "text": "真棒",
  "context": {
    "parent_text": "这游戏又炸服了，补偿就这？",
    "video_title": "新版本优化实录",
    "thread_texts": ["又闪退", "我这边也进不去"]
  }
}
```

**最小实现：**

- 在 `analyze()` 入口把 `context.parent_text` 和 `video_title` 拼成“语境提示”，只用于**反讽/立场规则**，不直接计入词典分；
- P0 的 `compute_score()` 增加 `context_penalty/bonus`，但保留“无上下文时行为不变”；
- 报告层增加“本楼上下文”字段，便于人工复核。

**预期收益：** 上下文 API 直接解决“真棒”在差评楼中被判正面；再配合 B 的“不一致检测”，才能解决“谢谢啊”无法关联“烫”的问题。两步都不需要训练。

#### B. 褒奖 × 负面事实的“不一致”检测器

这是文献中性价比最高的反讽线索（NTU、Ciron、Bilibili 数据集都指向它）。建议独立成一个模块 `nlp/incongruity.py`：

```python
PRAISE = {
    "真好", "真棒", "太强了", "太香了", "优秀", "良心", "良心发现",
    "谢谢", "感恩", "建议", "人才", "绝活", "不愧", "真会", "满分",
    "第一", "天花板", "封神", "绝了", "好活", "可以再", "赢麻了",
}
NEG_FACT = {
    "闪退", "掉帧", "卡顿", "卡死", "发热", "烫", "耗电", "断线", "掉线",
    "回档", "封号", "误封", "排队", "涨价", "保底", "歪了", "次次保底",
    "穿模", "和谐", "阉割", "逼氪", "退环境", "数值膨胀", "服务器炸了",
    "延迟", "跳票", "缩水", "修复了个寂寞", "补偿就这",
}
# 注意：
# 1) NEG_FACT 里有些词本身不是负面情绪词，而是“负面事实/事件”；
#    它们不应直接计负分，只用于和 PRAISE 构成不一致。
# 2) 中性的“事件词”不要直接放进来：补偿/修复/公告本身不是负面，
#    只有和“就这/了个寂寞/又”等组合时才成为负面事实。
```

打分建议（先用保守值，后续在标注集上校准）：

```python
def incongruity_score(text, context=None):
    score = 0.0
    if praise_in(text) and neg_fact_in(text):
        if same_clause(praise, neg_fact):
            score += 0.40          # 「优化真好，闪退两次」
        else:
            score += 0.20          # 跨小句
    if context and context.parent_text:
        if is_negative(context.parent_text) and praise_in(text) and not has_evidence(text):
            score += 0.20          # 差评楼里突然褒奖
    if has_sincerity_marker(text):  # 实测/亲测/数据/有截图/不是反讽
        score *= 0.35              # 注意：“真的觉得”也可能是反问，不要单独当真诚标记
    return min(1.0, score)
```

**关键约束：**

- `PRAISE` 和 `NEG_FACT` 必须是两个独立的词表；不要把“闪退”直接塞进情感词典当负词，否则“闪退已修复”会被误判。
- 不一致检测输出的是 `irony_prior`，不是最终标签；最终标签仍由“反讽分 + 极性 + 阈值”共同决定。
- 现有 `_LITERAL_CONTEXT`（词级“字面搭配豁免”）的思路可以复用，但要从“词的字面搭配”扩展到“句的事实一致性”。
- 先覆盖 10–15 个高频模板，再逐步扩展；不要一开始追求大而全。

#### C. 引用/转述归因：从“归零”改成“归因”

将 `_quote_spans` 的逻辑升级为三层：

1. **识别引用**：引号、`说/表示/公告/官方/听说/看到/有人说/据报道`；
2. **保留被引用内容的极性**，但标记 `reported=True`，不计入说话人立场；
3. **用引号外的立场标记判断说话人态度**：
   - 赞同：`我信了/确实/说得对/附议/＋1`；
   - 嘲讽：`笑死/典/绷不住/乐/你信吗/谁信啊/不会真有人信吧`；
   - 反对：`不是/错了/反对/你确定`。

伪代码：

```python
quote = find_quote(text)
if quote:
    quoted_polarity = score(quote.text)       # 保留
    speaker = detect_stance_outside(quote)    # 依据引号外文本
    if speaker == "mock":
        irony += 0.35
        stance = -sign(quoted_polarity) or -1
    elif speaker == "agree":
        stance = quoted_polarity
    else:
        stance = 0.0                          # 不确定，输出 uncertain
```

这样：

- `UP主说「这游戏太强了」，我信了` → `quoted=+`，`speaker=agree` → 弱正面；但“我信了”也可能是反语，需结合上下文/语气，证据不足时输出 `uncertain`；
- `看到有人说「太强了」，笑死` → `quoted=+`，`speaker=mock` → 负面 + 反讽；
- `官方公告说「已修复」，你信吗` → `quoted=+`，`speaker=mock` → 负面 + 反讽。

#### D. 反问/构式扩展

当前 `这也叫` 的正则是 `(?:这|那|它)?也(?:叫|配)(?:是)?`，漏掉“这也能叫”“这也配叫”“这算哪门子”。建议补：

```python
Construction("这也能叫", r"这(?:也)?(?:能|配|算)(?:叫|是|做)", -0.7, 0.7, "质疑",
             "反问式否定：不认可对象配得上某个称呼")
Construction("X在哪", r"(?:好|强|优秀|良心|诚意|优化|剧情)(?:在|儿)?哪", -0.5, 0.55, "质疑",
             "「好在哪/强在哪」是要求对方举证的反问")
Construction("不会真有人", r"(?:不会|难道)真有人.{0,12}(?:吧|吗)", -0.55, 0.6, "嘲讽",
             "预设对方观点荒谬，常见于阴阳怪气")
Construction("谁给的自信", r"(?:谁|哪个人|哪个策划)(?:给|教|想)的", -0.55, 0.6, "嘲讽",
             "质问对方资格")
```

同时要防误伤：真疑问（“这个在哪下载？”）不应触发；规则是“句内有评价性成分 + 疑问标记”才翻转。

#### E. 目标/立场抽取

建议先做**规则版**，不引入句法分析：

- 目标词典：游戏名、`策划/运营/数值/剧情/美术/建模/演出/配音/角色/UP主/层主/你/他`；
- 按标点/连词切分子句，把每个情感命中归到**最近的目标**；
- 回复关系：
  - 赞同：`+1/同意/确实/说得对/附议/支持`；
  - 反对：`不是/错了/反对/你确定/不敢苟同`；
  - 嘲讽：`笑死/典/乐/绷不住/急了`；
- 线程级：
  - `parent_stance` 与 `reply_stance` 同号 → 附和；
  - 异号且无转折 → 对立/争议；
  - 异号但有“虽然…但…” → 保留为复杂立场。

**收益：** 报告层可以从“这条评论是负面”升级为“这条评论在骂策划的数值，不在骂角色”；争议楼检测也从“关键词密度”升级为“立场对立”。

#### F. 不确定性与弃权

在输出中增加：

```json
{
  "label": "uncertain",
  "literal_polarity": 0.3,
  "speaker_stance": -0.4,
  "irony": 0.62,
  "uncertainty": 0.55,
  "evidence": ["引号外出现『笑死』", "褒奖与负面事实同句"],
  "context_used": ["parent_text"]
}
```

规则：

- 当 `irony` 高但 `literal_polarity` 与 `speaker_stance` 冲突时，不要强行二选一；
- 当证据只有单一弱信号（如单个“真好”）时，`uncertainty` 高；
- 下游可以按“覆盖率-风险”选择阈值，而不是被一个硬标签绑死。

#### G. P0 的具体改法

- `analyze_text()` 增加 `context` 参数；
- `compute_score()` 增加 `semantic_irony` 与 `context_conflict` 两个分量；
- `add_engine_signals()` 目前只把“阴阳/反讽、群体/标签、攻击/脏”三类引擎命中并入，建议扩展到“所有负向语义证据”，否则大量隐式负面不会被 P0 看到（[app.py](file:///D:/harness看这就行/01-bclens-评论情绪分析/bclens_web/app.py#L210-L246)）；
- 对“有反讽证据但词表无命中”的样本，至少给一个“需人工复核”标记，而不是 2–3 分低风险。

---

### 4.3 P1 中期：可选模型

#### A. 上下文感知的中文 PLM 微调

输入模板建议：

```text
[CLS] 视频：{video_title} [SEP] 父评论：{parent_text} [SEP] 目标评论：{text} [SEP]
```

多任务头：

- 情感三分类（pos/neg/neu）；
- 反讽二分类（irony/non-irony）；
- 目标分类（游戏/策划/角色/UP主/其他）；
- 可选：立场三分类（支持/反对/中立）。

训练要点：

- 类别加权或 focal loss，优先提升负面/反讽召回；
- **按线程/视频分组切分**，避免同线程泄漏；
- 先用 Ciron、Bilibili 上下文数据集做外部预训练/继续预训练，再用项目标注微调；
- 报告“无上下文 / 父评论 / 全线程”的消融；
- 现有 `ml/bert_classifier.py` 与 `ml/hybrid.py` 可复用，但不要把 500 条上的 `blend` 当成可靠融合；当前模型置信度均值只有 0.40、最高 0.51，`bert_first` 的 0.80 门槛从不触发（[README.md](file:///D:/harness看这就行/01-bclens-评论情绪分析/bclens/README.md#L146-L149)）。

#### B. 句对 NLI/矛盾特征

用中文 NLI 模型（CMNLI/OCNLI 微调的 RoBERTa 系）判断“父评论—回复”是蕴含、矛盾还是中立：

- 父评论负面 + 回复字面正面 + NLI=矛盾 → 反讽先验升高；
- 父评论正面 + 回复负面 + NLI=矛盾 → 立场反转；
- NLI 只作为特征，不单独决定标签；反讽本身不等于逻辑矛盾。

#### C. LLM 只做“低置信复核 / 弱标注 / 解释”

基于文献结论，LLM 不适合单独当反讽裁判，但适合：

- 对 `uncertainty` 高的样本做第二意见；
- 用 few-shot + 上下文生成弱标签，扩充训练集；
- 生成“为什么这是反讽”的解释，供人工复核；
- 成本控制：只对候选样本调用，不跑全量。

提示词建议：

- 给 2–4 个带上下文的 few-shot 例子；
- 要求输出 JSON：`{literal, stance, irony, target, reason}`；
- 明确“证据不足时输出 uncertain”，不要让模型硬猜；
- 用 SarcasmBench 的结论：**few-shot IO 优于 CoT**，不要强制长链推理。

#### D. 领域适配与数据增强

- 用项目已有 `mine` 新词发现 + 人工确认，持续补黑话；
- 用 LLM 对种子样本做改写/对抗生成（保持标签），但要用人工抽检防止标签漂移；
- 对“褒奖+负面事实”模板做受控合成，增加反讽召回。

---

### 4.4 P2 长期：数据飞轮与评测基础设施

1. **上下文评测集**：300–500 条线程级样本，包含父评论、回复、视频标题；分层覆盖反讽类型、目标、领域；2–3 人标注 + 仲裁。
2. **标注规范**：明确“字面极性 / 说话人立场 / 反讽 / 目标 / 不确定性”五个维度；先培训再标注；报告 κ。
3. **主动学习**：优先标注模型分歧大、`uncertainty` 高、反讽分高的样本。
4. **漂移监控**：按周/月统计新词命中率、反讽率、负面召回；词典和模型都要有版本。
5. **可选多模态**：B 站评论常带图片/表情包；CFMS/MCSD 表明图文/语音能提供额外线索，但优先级低于文本上下文。

---

### 4.5 优先级矩阵

| 改动 | 影响 | 成本 | 风险 | 建议 |
|---|---|---|---|---|
| 上下文信封 API | 高 | 低 | 低 | **先做** |
| 褒奖×负面事实不一致检测 | 高 | 低 | 中（误伤真心夸奖） | **先做，保守阈值** |
| 引用/转述归因 | 高 | 中 | 中（引用识别错误） | **先做** |
| 反问构式扩展 | 中高 | 低 | 低 | 先做 |
| 目标/立场抽取（规则版） | 高 | 中 | 中 | 先做 |
| 不确定性/弃权输出 | 高 | 低 | 低 | 先做 |
| 上下文 PLM 微调 | 高 | 高 | 中（标注不足） | P1 |
| NLI 句对特征 | 中 | 中 | 中 | P1 |
| LLM 复核/弱标注 | 中高 | 中 | 中（成本/幻觉） | P1，限定候选 |
| 多模态 | 中 | 高 | 高 | P2 |

---

## 5. 评测方案：把“感觉变好了”变成“可证明变好了”

### 5.1 指标

| 维度 | 指标 |
|---|---|
| 总体 | 宏 F1、每类召回（尤其负面/反讽）、准确率 + 多数类基线 |
| 反讽 | 反讽类 F1、PR-AUC、Recall@Precision=0.8 |
| 校准 | ECE、可靠性曲线、Brier score |
| 弃权 | 覆盖率-风险曲线（coverage-risk） |
| 现象级 | 引用/转述、反问、目标归属、转折、否定的子集 F1 |
| 稳定性 | bootstrap 95% CI；按线程/视频分组的方差 |

### 5.2 数据切分

- **按线程/视频/用户分组切分**，不能随机切；
- 训练/验证/测试的比例建议 60/15/25；
- 外部数据（Ciron/Bilibili）只用于预训练或特征学习，不能混进测试集；
- 报告“自然分布”和“平衡子集”两套数字，避免平衡集高估。

### 5.3 必做的消融

| 实验 | 对比 |
|---|---|
| 上下文消融 | 无上下文 vs 父评论 vs 父评论+标题 vs 全线程 |
| 反讽模块消融 | 去掉不一致检测 / 去掉引用归因 / 去掉反问构式 |
| 模型消融 | 规则 vs 规则+上下文特征 vs 上下文 PLM vs 上下文 PLM+LLM 复核 |
| 目标消融 | 单标签 vs 目标级标签 |
| 标注消融 | 单人标注 vs 多人+仲裁 |

### 5.4 样本量与统计

- 500 条标注的 95% CI 约 ±4pp；要检测 3pp 的提升，通常需要数千条，或使用配对 bootstrap/贝叶斯方法；
- 反讽只占 11%，要评估反讽 F1，测试集至少需要数百条正例；
- 报告置信区间，不报单点“最好结果”。

---

## 6. 风险与边界

1. **不要破坏 P0 的零依赖承诺。** 上下文/规则改动可以零依赖；模型/LLM 必须是可选层，缺依赖时退回规则。
2. **上下文可能有害。** Reddit 的反例说明噪声上下文会降低性能；所有上下文功能都要可关闭、可消融。
3. **隐私与合规。** 用户历史、跨视频追踪涉及隐私；P0 不应默认采集，需明确告知与开关。
4. **LLM 幻觉与成本。** LLM 可能编造理由；只用于候选复核/弱标注，并保留人工抽检。
5. **标注主观性。** 反讽本身有边界争议；不要用单条标注当绝对真理；需要规范、培训和仲裁。
6. **过拟合 500 条。** 当前模型置信度低、`blend` 退化，说明标注量不足；优先扩标注/外部数据，而不是反复调阈值。
7. **词典维护是长期成本。** 黑话每周变化；`mine` + 人工确认的飞轮不能停，但不要把词典当唯一护城河。

---

## 7. 参考文献

[1] Xiang, R., Gao, X., Long, Y., Li, A., Chersoni, E., Lu, Q., & Huang, C.-R. (2020). **Ciron: a New Benchmark Dataset for Chinese Irony Detection.** LREC 2020, pp. 5714–5720. [ACL Anthology](https://aclanthology.org/2020.lrec-1.701/) / [PDF](https://aclanthology.org/2020.lrec-1.701.pdf)

[2] Tang, Y.-J., & Chen, H.-H. (2014). **Chinese Irony Corpus Construction and Ironic Structure Analysis.** COLING 2014, pp. 1269–1278. [ACL Anthology](https://aclanthology.org/C14-1120/)（NTU Irony Corpus，1,005 条确认反讽；模式筛选、只有正例）

[3] Utsumi, A. (2000). **Verbal irony as implicit display of ironic environment: Distinguishing ironic utterances from nonirony.** *Journal of Pragmatics*, 32(12), 1777–1806.

[4] 韦斯羽, 朱广丽, 谈光璞, 张顺香 (2024). **融合反讽语言特征的反讽语句识别模型.** 智能系统学报, 19(3), 689–696. [PDF](https://tis.hrbeu.edu.cn/OA/pdfdow.aspx?Sid=202209021)

[5] Zhang, L., Zhao, X., Mao, Q., Yang, Y., Li, D., & Wang, H. (2025). **A Novel Retrospective-Reading Model for Detecting Chinese Sarcasm Comments of Online Social Network.** *IEEE Transactions on Computational Social Systems*. [OpenReview](https://openreview.net/forum?id=VsRw2EfzyJ)

[6] Ghosh, D., Fabbri, A. R., & Muresan, S. (2018). **Sarcasm Analysis Using Conversation Context.** *Computational Linguistics*, 44(4), 755–792. [ACL Anthology](https://aclanthology.org/J18-4009/)

[7] Dong, X., Li, C., & Choi, J. D. (2020). **Transformer-based Context-aware Sarcasm Detection in Conversation Threads from Social Media.** FigLang 2020. [ACL Anthology](https://aclanthology.org/2020.figlang-1.38/) / [PDF](https://arxiv.org/pdf/2005.11424)

[8] Baruah, A., Das, K., Barbhuiya, F., & Dey, K. (2020). **Context-Aware Sarcasm Detection Using BERT.** FigLang 2020, pp. 83–87. [ACL Anthology](https://aclanthology.org/2020.figlang-1.12/)

[9] Zhang, Y., Zou, C., Lian, Z., Tiwari, P., & Qin, J. (2024). **SarcasmBench: Towards Evaluating Large Language Models on Sarcasm Understanding.** arXiv:2408.11319. [arXiv](https://arxiv.org/abs/2408.11319)

[10] Zhang, J., Huang, H.-Y., Tang, C., Yang, Y., & Wu, Y. (2026). **CFMS: Towards Explainable and Fine-Grained Chinese Multimodal Sarcasm Detection Benchmark.** arXiv:2604.16372. [arXiv](https://arxiv.org/abs/2604.16372)（预印本，κ≈0.69）

[11] Gao, X., et al. (2025). **A Multimodal Chinese Dataset for Cross-lingual Sarcasm Detection.** Interspeech 2025. [ISCA Archive](https://www.isca-archive.org/interspeech_2025/gao25f_interspeech.html)（MCSD，κ=0.74/0.79）

[12] bclens_web. `data/trigger_lexicon.json`（235 条词目 + 7 条正则）. [文件](file:///D:/harness看这就行/01-bclens-评论情绪分析/bclens_web/data/trigger_lexicon.json)

[13] bclens_web. `app.py`：`compute_score` / `analyze_text`. [app.py](file:///D:/harness看这就行/01-bclens-评论情绪分析/bclens_web/app.py#L249-L285) / [analyze_text](file:///D:/harness看这就行/01-bclens-评论情绪分析/bclens_web/app.py#L382-L500)

[14] 陆靓倩, 王中卿, 周国栋 (2023). **结合多种语言学特征的中文隐式情感分类.** 计算机科学, 50(12), 255–261. [PDF](https://www.jsjkx.com/fileup/1002-137X/PDF/1002-137X-2023-50-12-255.pdf)（SMP2021-ECISA；语言特征 + BERT 约 78–80 F1）

[15] 赵容梅, 熊熙, 琚生根, 李中志, 谢川 (2020). **基于混合神经网络的中文隐式情感分析.** 四川大学学报（自然科学版）, 57(2). [PDF](https://science.scu.edu.cn/rc-pub/front/front-article/download/45823506/lowqualitypdf/%E5%9F%BA%E4%BA%8E%E6%B7%B7%E5%90%88%E7%A5%9E%E7%BB%8F%E7%BD%91%E7%BB%9C%E7%9A%84%E4%B8%AD%E6%96%87%E9%9A%90%E5%BC%8F%E6%83%85%E6%84%9F%E5%88%86%E6%9E%90.pdf)（隐式情感约 77% 准确率）

[16] Zhang, W., Deng, Y., Liu, B., Pan, S., & Bing, L. (2024). **Sentiment Analysis in the Era of Large Language Models: A Reality Check.** Findings of NAACL 2024. [ACL Anthology](https://aclanthology.org/2024.findings-naacl.246/)

[17] Ji, S., Zhang, L., Niu, L., & Zheng, Q. (2025). **Evaluation of Chinese Sentiment Analysis for Lightweight LLM.** AIBDF '24, pp. 528–534. [ACM DL](https://dl.acm.org/doi/10.1145/3718491.3718578)（6–7B 国产模型；微调后 3.45% 参数达到 ChatGPT 95.2% 性能）

[18] bclens. `nlp/sentiment.py`：反讽分与标签的耦合逻辑. [sentiment.py](file:///D:/harness看这就行/01-bclens-评论情绪分析/bclens/bclens/nlp/sentiment.py#L911-L976)

[19] Wallace, B. C., Choe, D. K., & Charniak, E. (2015). **Sparse, Contextually Informed Models for Irony Detection: Exploiting User Communities, Entities and Sentiment.** ACL-IJCNLP 2015, pp. 1035–1044. [ACL Anthology](https://aclanthology.org/P15-1100/)

[20] Zheng, Z., Zhang, Y., Sheng, J., Yu, J., & Song, Z. (2026). **Surfacing the Unsaid: CUE-Bench for Affective Stance in Chinese Discourse.** EMNLP 2026 (预印本). [arXiv](https://arxiv.org/abs/2608.10810)

[21] bclens. `README.md`：500 条人工标注、多数类基线、置信区间与 κ. [README.md](file:///D:/harness看这就行/01-bclens-评论情绪分析/bclens/README.md#L119-L135)

[22] 周荣翔, 贾修一 (2019). **中文反语识别特征分析.** 山东大学学报（工学版）, 49(1), 41–46. [文章页](http://gxbwk.njournal.sdu.edu.cn/CN/10.6040/j.issn.1672-3961.0.2018.341)（手工特征提升幅度有限）

[23] Context-Based Sarcasm Detection Model in Chinese Social Media Using BERT and Bi-GRU Models. CEUR-WS Vol-3150. [PDF](https://ceur-ws.org/Vol-3150/short6.pdf)

[24] FanChuan: A Multilingual and Graph-Structured Benchmark For Parody Detection and Analysis. arXiv:2502.16503. [arXiv](https://arxiv.org/abs/2502.16503)（戏仿/反讽语境下情感分类显著下降；加入被评论对象作为上下文可提升）

[25] CWSXLNet: A Sentiment Analysis Model Based on Chinese Word Segmentation Information Enhancement. *Applied Sciences*, 2023, 13(6), 4056. [MDPI](https://www.mdpi.com/2076-3417/13/6/4056)（ChnSentiCorp 上 92.90 F1）

[26] A GAN and LLM-Driven Data Augmentation Framework for Dynamic Linguistic Pattern Modeling in Chinese Sarcasm Detection. arXiv:2604.08381. [arXiv](https://arxiv.org/abs/2604.08381)（SinaSarc：20,000 条，含主题/评论层级/用户历史行为；预印本，结果待复现）

---

## 附录 A：探针复现方式

当前结果由以下调用直接得到（无任何训练/外部模型）：

```python
from bclens.nlp.sentiment import SentimentEngine
e = SentimentEngine()
for text in [...]:
    r = e.analyze(text)
    print(text, r.label, r.normalized, r.irony_score, r.hits)
```

P0 侧：

```python
import sys
sys.path.insert(0, "bclens_web")
import app
print(app.analyze_text("优化做得真好，进游戏三分钟闪退两次"))
```

> 注意：探针只用于说明“当前行为”，不是正式评测；正式结论应使用 §5 的评测方案。

---

## 附录 B：建议的 issue/backlog 拆分

- [ ] **P0-1 上下文信封**：`analyze(text, context)` + HTTP `context` 字段 + 向后兼容
- [ ] **P0-2 不一致检测**：`PRAISE` / `NEG_FACT` 词表 + 同句/跨句打分 + 真诚标记抑制
- [ ] **P0-3 引用/转述归因**：引用识别 + `reported` 标记 + 引号外立场分类
- [ ] **P0-4 反问构式扩展**：`这也能叫`、`X在哪`、`不会真有人`、`谁给的自信`
- [ ] **P0-5 目标/立场规则**：目标词典 + 子句归属 + 回复关系
- [ ] **P0-6 不确定性输出**：`uncertainty` + `uncertain` 标签 + 覆盖率-风险
- [ ] **EVAL-1 上下文评测集**：300–500 线程级样本，2–3 人标注 + 仲裁
- [ ] **EVAL-2 指标**：宏 F1、反讽 F1、PR-AUC、ECE、分组切分、bootstrap CI
- [ ] **P1-1 上下文 PLM**：标题/父评论/目标拼接 + 多任务头 + 分组切分
- [ ] **P1-2 NLI 特征**：父评论-回复矛盾度
- [ ] **P1-3 LLM 复核**：仅低置信/高反讽候选，few-shot JSON，人工抽检
