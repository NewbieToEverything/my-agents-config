#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

path = Path(os.environ["FAKE_SCHEDULER_CALLS"])
with path.open("a", encoding="utf-8") as stream:
    stream.write(json.dumps({"args": sys.argv[1:]}) + "\n")
print("scheduled")
