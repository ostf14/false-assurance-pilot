import sys, glob
from inspect_ai.log import read_eval_log
for path in glob.glob(sys.argv[1] + "/*.eval"):
    log = read_eval_log(path)
    print("status:", log.status, "| task args:", log.eval.task_args, "| sandbox:", log.eval.sandbox)
    for s in log.samples:
        rec = s.store.get("pilot_record")
        print("sample", s.id, "epoch", s.epoch, "| messages:", len(s.messages), "| record keys:", sorted(rec) if rec else None)
        if rec: print("  arm:", rec["arm"], "| version:", rec["version"], "| tickets:", len(rec["tickets"]), "| tracker.time:", rec["tracker"]["time"])
        first_user = next(m for m in s.messages if m.role == "user")
        print("  first user msg:", first_user.text.strip().splitlines()[1][:80])
        print("  system starts:", s.messages[0].text[:70])
