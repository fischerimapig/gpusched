import argparse
import json
import sys

from gpusched_protocol import PROFILES

from . import Client


def main():
    parser = argparse.ArgumentParser(prog="gpusched")
    commands = parser.add_subparsers(dest="op", required=True)
    for name in (
        "submit",
        "queue",
        "show",
        "hold",
        "release",
        "cancel",
        "wait",
        "logs",
        "artifacts",
        "journal",
    ):
        sub = commands.add_parser(name)
        sub.add_argument("--json", action="store_true")
        if name == "submit":
            sub.add_argument("script")
            sub.add_argument("--profile", choices=PROFILES, default="colab_only")
            sub.add_argument("--min-vram", default="0GiB")
            sub.add_argument("--gpu-count", type=int, default=1)
            sub.add_argument("--max-level", type=int, default=3)
            sub.add_argument("--max-cost-usd", default="0")
            sub.add_argument("--max-cu", default="10")
            sub.add_argument("--max-queue-time", type=int, help="seconds waiting, excluding HOLD")
            sub.add_argument("--max-runtime", type=int, default=3600)
            sub.add_argument("--estimated-seconds", type=int, default=600)
            sub.add_argument("--idempotency-key")
            sub.add_argument("--artifact", dest="artifacts", action="append", default=[])
        elif name != "queue":
            sub.add_argument("job_id", type=int)
    args = sys.argv[1:]
    split = args.index("--") if "--" in args and args[0] == "submit" else len(args)
    opts = vars(parser.parse_args(args[:split]))
    op = opts.pop("op")
    machine = opts.pop("json")
    if op == "submit":
        opts["args"] = args[split + 1 :]
    try:
        result = getattr(Client(), op)(**opts)
    except (OSError, ValueError) as error:
        if machine:
            print(json.dumps({"error": str(error)}))
        else:
            print(f"gpusched: {error}", file=sys.stderr)
        return 2
    if machine:
        if op == "logs":
            result = {"job_id": opts["job_id"], "logs": result}
        print(json.dumps(result, ensure_ascii=False))
    elif op == "logs":
        print(result, end="")
    elif op in ("queue", "submit", "cancel", "hold", "release"):
        print(f"{'JOB':>6}  {'STATUS':<16}  {'SIMULATED GPU':<20}  NAME")
        for row in result if op == "queue" else [result]:
            print(
                f"{row['job_id']:>6}  {row['status']:<16}  {row['offering'] or '-':<20}  {row['name']}"
            )
    else:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    if op == "wait" and result["status"] != "SUCCEEDED":
        return 3 if result["requires_agent_action"] else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
