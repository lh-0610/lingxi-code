"""semantic_search 的召回评测：在 fixture/（一个小的待办同步客户端，Python + JS）上跑 cases.json 里的
自然语言查询，量 recall@k——期望的文件 + 符号出现在前 k 条结果里的查询占多少。

两种跑法：
- 单元测试（scripts/test_semantic_search.py）用假嵌入（词袋哈希）跑，只验证整条管线通、量出
  一个基线数字；假嵌入只认字面重合，数字不代表语义召回的水平。
- 真嵌入：`python scripts/evals/semantic_search/recall.py`，用 config.json 里知识库的嵌入配置
  （rag.embed_model / embed_base_url / embed_api_key）。**会调用嵌入 API、花钱**（fixture 约 60 块，
  十几次请求，几分钱），跑之前先确认。

命中判定：结果的路径等于期望文件，且符号名里含期望的符号（整个文件一块时符号名列的是文件里定义的名字，
也算）。
"""
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE = os.path.join(HERE, "fixture")
CASES = os.path.join(HERE, "cases.json")


def load_cases() -> list[dict]:
    with open(CASES, encoding="utf-8") as f:
        return json.load(f)


def copy_fixture(dst: str) -> str:
    """把 fixture 复制到 dst/project（评测改不改它都不碰仓库里那份）。"""
    target = os.path.join(dst, "project")
    shutil.copytree(FIXTURE, target)
    return target


def is_hit(hit: dict, case: dict) -> bool:
    return hit["source"] == case["file"] and case["symbol"] in (hit.get("symbol") or "")


def run_recall(root: str, ecfg, k: int = 5) -> dict:
    """返回 {recall, k, rows: [{query, rank(0 = 没命中), top}]}。"""
    from src.rag import code_index
    code_index.ensure_ready(root, ecfg, wait_s=600)
    rows = []
    for case in load_cases():
        res = code_index.search(root, case["query"], ecfg, top_k=k)
        rank = next((i for i, h in enumerate(res["hits"], 1) if is_hit(h, case)), 0)
        rows.append({"query": case["query"], "rank": rank,
                     "top": [f"{h['source']}:{h['start']} {h['symbol']}" for h in res["hits"][:3]]})
    recall = sum(1 for r in rows if r["rank"]) / len(rows)
    return {"recall": recall, "k": k, "rows": rows}


def _main():
    import argparse
    root_dir = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
    ap = argparse.ArgumentParser(description="semantic_search recall@k（真嵌入，花钱）")
    ap.add_argument("--config", default=os.path.join(root_dir, "config.json"),
                    help="读嵌入配置的 config.json（默认仓库根下的）")
    ap.add_argument("-k", type=int, default=5)
    args = ap.parse_args()
    if not os.path.isfile(args.config):
        sys.exit(f"找不到配置文件 {args.config}（用 --config 指定）")
    sys.path.insert(0, root_dir)
    tmp = tempfile.mkdtemp(prefix="lingxi-semsearch-eval-")
    # 索引放临时目录、不进用户数据目录；配置照读用户的（要里面的嵌入 key）
    os.environ["LINGXI_DATA_DIR"] = os.path.join(tmp, "data")
    os.environ["LINGXI_CONFIG_PATH"] = os.path.abspath(args.config)
    from src.rag import code_index
    ecfg = code_index.EmbedConfig.from_config()
    if ecfg.missing():
        sys.exit(f"嵌入没配好：{ecfg.missing()}")
    project = copy_fixture(tmp)
    out = run_recall(project, ecfg, k=args.k)
    print(f"嵌入模型 {ecfg.model}：recall@{out['k']} = {out['recall']:.2f}")
    for r in out["rows"]:
        mark = f"第 {r['rank']} 条" if r["rank"] else "未命中"
        print(f"  [{mark}] {r['query']}  →  {r['top'][0] if r['top'] else '-'}")


if __name__ == "__main__":
    _main()
