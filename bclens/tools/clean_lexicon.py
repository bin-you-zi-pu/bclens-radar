"""词库清理：移除有害变体并保留可追溯记录。

清理三类问题：
1. 单字变体（如「哈哈哈哈」的变体「哈」）——会在任意词内部误命中；
2. 与另一库词条同形且语义冲突的变体（如负面库单字「笑」的变体「笑死」，
   与正面库的独立词条「笑死」冲突，导致善意大笑被判成嘲讽）；
3. 人工点名的噪音变体。
"""
import sys, json, pathlib, shutil, datetime
sys.stdout.reconfigure(encoding="utf-8")

DATA = pathlib.Path(r"D:\harness看这就行\bclens\bclens\nlp\data")
log = []


def load(name):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def backup(path):
    dst = path.with_suffix(path.suffix + ".orig")
    if not dst.exists():
        shutil.copy2(path, dst)
        log.append("备份 %s -> %s" % (path.name, dst.name))


neg_p = DATA / "slang_negative.json"
pos_p = DATA / "slang_positive.json"
backup(neg_p)
backup(pos_p)

neg = load(neg_p.name)
pos = load(pos_p.name)

pos_terms = {d["term"] for d in pos}
neg_terms = {d["term"] for d in neg}

# 需要从「变体」中剔除的写法：它们是某些含混单字词条的变体，
# 但本身就带有明确的（且相反的）语义，应由独立词条承载。
HARMFUL_VARIANTS = {
    "笑死", "笑死我了", "哈哈笑死", "笑嘻了", "笑嘻",   # 善意大笑，被单字「笑」吞掉
    "哈", "哈哈", "哈哈哈哈",                          # 单字/纯笑声，易误命中
}

stats = {"single_char": 0, "harmful": 0, "conflict": 0}

for lib_name, lib, other_terms in (("负面库", neg, pos_terms), ("正面库", pos, neg_terms)):
    for d in lib:
        term = d["term"]
        kept = []
        for v in d.get("variants", []):
            v = (v or "").strip()
            if not v:
                continue
            # 1) 单字变体
            if len(v) == 1 and v != term:
                stats["single_char"] += 1
                log.append("[%s] %r 移除单字变体 %r" % (lib_name, term, v))
                continue
            # 2) 点名噪音变体
            if v in HARMFUL_VARIANTS and v != term:
                stats["harmful"] += 1
                log.append("[%s] %r 移除冲突变体 %r" % (lib_name, term, v))
                continue
            # 3) 与另一库的独立词条同形 → 让位给独立词条
            if v in other_terms and v != term:
                stats["conflict"] += 1
                log.append("[%s] %r 移除与另一库词条同形的变体 %r" % (lib_name, term, v))
                continue
            kept.append(v)
        d["variants"] = kept

# 单字词条本身如果只是「笑」「哈」这类，且没有实际信息，降权处理
for d in neg:
    if d["term"] == "笑":
        d["weight"] = 0.45
        d["note"] = (d.get("note", "") +
                     " ｜清理：已移除「笑死/笑嘻了」等善意笑声变体，本词条仅保留嘲讽用法。")
        log.append("[负面库] '笑' 权重 0.5 -> 0.45，并补充清理说明")

neg_p.write_text(json.dumps(neg, ensure_ascii=False, indent=2), encoding="utf-8")
pos_p.write_text(json.dumps(pos, ensure_ascii=False, indent=2), encoding="utf-8")

log_path = DATA / "lexicon_cleanup_log.txt"
header = "词库清理日志  %s\n%s\n" % (
    datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "=" * 60)
log_path.write_text(header + "\n".join(log) + "\n", encoding="utf-8")

print("清理统计：单字变体 %d | 冲突变体 %d | 同形让位 %d" %
      (stats["single_char"], stats["harmful"], stats["conflict"]))
print("日志 ->", log_path)
print("\n明细：")
for line in log[:40]:
    print("  " + line)
if len(log) > 40:
    print("  ...（其余 %d 条见日志文件）" % (len(log) - 40))

# 回读校验
for p in (neg_p, pos_p):
    d = json.loads(p.read_text(encoding="utf-8"))
    print("  %s 回读通过，%d 条" % (p.name, len(d)))
