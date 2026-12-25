"""Used by the referee to run your sealed programs. You do not need it, but you can read what it does."""
import importlib
import json
import os
import sys


def main():
    out = os.fdopen(os.dup(1), "w", encoding="utf-8")
    sys.stdout = sys.stderr                 # prints of your program must not mix with the answers
    program, error = None, None
    try:
        module = importlib.import_module(sys.argv[1])
        program = {"world_model": lambda: module.WorldModel(), "policy": lambda: module.Policy(), "dream": lambda: module}[sys.argv[1]]()
    except BaseException as e:
        error = f"{type(e).__name__}: {e}"
    for line in sys.stdin:
        message = json.loads(line)
        answer = None
        try:
            if error:
                pass
            elif "obs" in message:
                program.observe(message["obs"])
                continue
            elif "predict" in message:
                q = message["predict"]
                said = program.predict(q["actions"], q["horizons"]) or {}
                answer = {str(k): v for k, v in said.items()}
            elif "act" in message:
                choice = program.act(message["act"])
                answer = [[int(v) for v in choice[0]], int(choice[1])] if choice else None
            elif "dream" in message:
                q = message["dream"]
                answer = {str(k): float(v) for k, v in program.answer(q["questions"], q["days"]).items()}
        except Exception as e:
            if "obs" in message:
                continue                    # one bad observation does not end the day
            print(json.dumps({"failed": f"{type(e).__name__}: {e}"}), file=out, flush=True)
            continue
        if "obs" in message:
            continue
        print(json.dumps({"error": error} if error else {"answer": answer}, default=float), file=out, flush=True)


main()
