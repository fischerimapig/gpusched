import sys
from pathlib import Path

message = "Hello, " + (sys.argv[1] if len(sys.argv) > 1 else "GPU scheduler")
print(message)
Path("result.txt").write_text(message + "\n", encoding="utf-8")
