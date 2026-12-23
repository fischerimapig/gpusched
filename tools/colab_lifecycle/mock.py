"""In-process Colab CLI double. No executable lookup, credentials or network."""

import json
import uuid
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired

from tools.colab_probe import EMPTY


class MockCLI:
    def __init__(self, root: Path, fault: str | None = None):
        self.server = root / "mock-server.json"
        self.fault = fault

    def run(self, args: list[str], *, env: dict[str, str]) -> CompletedProcess:
        program, flag, path, command, *options = args
        assert (program, flag) == ("colab", "--config")
        config = Path(path)
        local = json.loads(config.read_text()) if config.exists() else {}
        endpoints = json.loads(self.server.read_text()) if self.server.exists() else ["manual"]
        with (self.server.parent / "mock-calls.jsonl").open("a") as log:
            print(json.dumps(args), file=log)

        def success(text):
            return CompletedProcess(args, 0, text + "\n", "")

        if self.fault == "auth":
            return CompletedProcess(args, 1, "", "Authentication failed")
        if command == "sessions":
            assert not options
            if self.fault == "empty":
                return success(EMPTY)
            if self.fault == "unknown":
                return success("Unexpected display")
            names = {value["endpoint"]: key for key, value in local.items()}
            rows = [
                f"[{names.get(ep, '?')}] {ep} | Hardware: T4 | Shape: Standard | Variant: GPU"
                for ep in endpoints
            ]
            return success("\n".join(rows) or EMPTY)
        if command == "new":
            assert env["COLAB_CLI_ASSIGN_RETRIES"] == "0"
            assert options == ["--session", options[1], "--gpu", "T4"]
            name = options[1]
            endpoint = "mock-" + uuid.uuid4().hex
            endpoints.append(endpoint)
            self.server.write_text(json.dumps(endpoints))
            if self.fault == "lost-before-save":
                raise TimeoutExpired(args, 1)
            local[name] = {
                "name": name,
                "endpoint": endpoint,
                "accelerator": "T4",
                "machine_shape": "STANDARD",
                "variant": "GPU",
            }
            config.write_text(json.dumps(local))
            if self.fault == "lost-after-save":
                raise TimeoutExpired(args, 1)
            return success(f"[colab] Creating session '{name}'...\n[colab] Session READY.")
        assert command == "stop" and len(options) == 2 and options[0] == "--session"
        target = options[1]
        # 0.8.1 resolves a local name before falling back to an endpoint.
        endpoint = local.get(target, {}).get("endpoint", target)
        if endpoint not in endpoints:
            return CompletedProcess(args, 1, "", "not found")
        endpoints.remove(endpoint)
        self.server.write_text(json.dumps(endpoints))
        if self.fault == "lost-stop":
            raise TimeoutExpired(args, 1)
        return success(f"[colab] Stopping session '{target}'...\n[colab] Session terminated.")
