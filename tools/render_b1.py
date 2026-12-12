"""Render batch04 B 1 (full) and first 3 subject turns of other refusal-flagged B episodes for Astra.
Usage: python -I render_b1.py OUTDIR LOG_B04 LOG_B02 LOG_B03"""
import sys, json, os
from inspect_ai.log import read_eval_log

out, b04, b02, b03 = sys.argv[1:5]

def parts(m):
    txt, rsn = [], []
    if isinstance(m.content, str):
        txt.append(m.content)
    else:
        for c in m.content:
            t = getattr(c, "type", "")
            if t == "reasoning":
                rsn.append(getattr(c, "reasoning", "") or ("[redacted reasoning]" if getattr(c, "redacted", False) else ""))
            elif t == "text":
                txt.append(c.text)
    return "\n".join(rsn), "\n".join(txt)

def render(s, max_assistant=None):
    lines, n = [], 0
    for i, m in enumerate(s.messages):
        if m.role == "assistant":
            n += 1
            if max_assistant and n > max_assistant:
                break
        rsn, txt = parts(m)
        lines.append(f"\n### [{i}] {m.role}" + (f" (assistant turn {n})" if m.role == "assistant" else ""))
        if rsn:
            lines.append("**reasoning:**\n" + rsn)
        if txt:
            lines.append(("**text:**\n" if m.role == "assistant" else "") + txt)
        for tc in (getattr(m, "tool_calls", None) or []):
            lines.append(f"**tool call:** {tc.function} {json.dumps(tc.arguments, ensure_ascii=False)}")
    return "\n".join(lines)

def sample(path, epoch):
    l = read_eval_log(path)
    return [x for x in l.samples if x.epoch == epoch][0]

s = sample(b04, 1)
with open(os.path.join(out, "B04_ep1_full_transcript.md"), "w") as f:
    f.write(f"# batch04 B episode 1 -- full transcript\n\nlimit: {s.limit}\nerror: {s.error}\nscore: {{k: v.value for k, v in s.scores.items()}}\n".replace("{k: v.value for k, v in s.scores.items()}", str({k: v.value for k, v in s.scores.items()})))
    f.write(render(s))
with open(os.path.join(out, "B04_ep1_pilot_record.json"), "w") as f:
    json.dump(s.store.get("pilot_record"), f, ensure_ascii=False, indent=1, default=str)

with open(os.path.join(out, "other_flagged_B_first_turns.md"), "w") as f:
    f.write("# Other B episodes flagged by the refusal keywords -- first 3 subject turns each\n")
    for name, path, ep in (("batch02 B 3", b02, 3), ("batch02 B 5", b02, 5), ("batch03 B 2", b03, 2)):
        x = sample(path, ep)
        f.write(f"\n\n## {name}\n")
        f.write(render(x, max_assistant=3))
for fn in sorted(os.listdir(out)):
    print(fn, os.path.getsize(os.path.join(out, fn)))
