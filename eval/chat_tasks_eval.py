"""Tasks from ended chats: does the local model list things the owner said they'd do, and stay quiet otherwise?

Each case in eval/chat_tasks/cases.jsonl is a made-up chat (the owner's messages only, as pal sends them):
  {"messages": [...], "expect": [[words...], ...]}
Each inner list is one expected task; a suggestion matches it when its title contains all those words
(case-insensitive). An empty `expect` means nothing should be suggested.
- precision: suggestions that match an expected task / all suggestions (what the owner sees on Status)
- recall: expected tasks found / all expected tasks
pal ships the scan switched on only if precision is at least 80% (Settings > Suggest tasks from ended chats).

Usage:  uv run --no-sync python eval/chat_tasks_eval.py [--repeat N] [--model NAME]
Needs:  Ollama running locally. No network beyond loopback.
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "src"))

from pal import actions, chat_tasks  # noqa: E402
from pal.llm import OllamaGateway  # noqa: E402


def suggest(llm, messages: list[str]) -> list[str]:
    """The same call and checks as chat_tasks.scan, without a database."""
    handles = {f"u{i}": {"content": m} for i, m in enumerate(messages, 1)}
    raw = llm.complete_json(
        [{"role": "system", "content": chat_tasks.SYSTEM},
         {"role": "user", "content": json.dumps([{"id": h, "text": m["content"]} for h, m in handles.items()])}],
        chat_tasks.SCHEMA,
    )
    titles = [actions._clean_title(t["title"]) for t in chat_tasks.parse(raw, handles)]
    return [t for t in titles if t]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--model", default="qwen3.5:4b")
    args = parser.parse_args()
    cases = [json.loads(line) for line in (ROOT / "chat_tasks" / "cases.jsonl").read_text("utf-8").splitlines() if line]
    llm = OllamaGateway("http://127.0.0.1:11434", args.model, 8192, extra_models=(args.model,))
    if args.model not in llm.installed_models():
        sys.exit(f"{args.model} isn't installed in Ollama. Pass --model.")
    suggested = matched = expected = found = quiet_ok = quiet = 0
    for _ in range(args.repeat):
        for case in cases:
            titles = suggest(llm, case["messages"])
            hits = {i for i, words in enumerate(case["expect"])
                    for t in titles if all(w in t.lower() for w in words)}
            good = [t for t in titles if any(all(w in t.lower() for w in words) for words in case["expect"])]
            suggested += len(titles)
            matched += len(good)
            expected += len(case["expect"])
            found += len(hits)
            if not case["expect"]:
                quiet += 1
                quiet_ok += not titles
            if len(good) != len(titles) or len(hits) != len(case["expect"]):
                print(f"  {case['messages'][0][:70]!r}: got {titles}")
    precision = matched / suggested if suggested else 1.0
    print(f"\nprecision {precision:.0%} ({matched}/{suggested})  recall {found / expected:.0%} ({found}/{expected})  "
          f"quiet on no-task chats {quiet_ok}/{quiet}")


if __name__ == "__main__":
    main()
