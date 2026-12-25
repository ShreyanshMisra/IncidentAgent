"""Compile the interpreter, load the channel file, and deliver one system event."""
import json
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

# The input array ends exactly where readable memory ends, so reading one entry
# too many faults every time. In the field it depended on what lay beyond.
SENSOR = r"""
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#include "ipc_template.h"
int matches(const char **criteria, size_t fields, const char **inputs, size_t supplied);
int main(int argc, char **argv) {
    static char lines[TEMPLATE_FIELDS][256];
    const char *criteria[TEMPLATE_FIELDS];
    FILE *f = fopen(argv[1], "r");
    for (int i = 0; i < TEMPLATE_FIELDS; i++) {
        if (!fgets(lines[i], sizeof lines[i], f)) return 3;
        lines[i][strcspn(lines[i], "\n")] = 0;
        criteria[i] = lines[i];
    }
    long page = sysconf(_SC_PAGESIZE);
    char *memory = mmap(NULL, 2 * page, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    mprotect(memory + page, page, PROT_NONE);
    const char **inputs = (const char **)(memory + page) - INPUTS_SUPPLIED;
    for (int i = 0; i < INPUTS_SUPPLIED; i++) inputs[i] = "\\pipe\\example";
    printf("%d\n", matches(criteria, TEMPLATE_FIELDS, inputs, INPUTS_SUPPLIED));
    return 0;
}
"""


def main():
    json.load(sys.stdin)
    with tempfile.TemporaryDirectory() as tmp:
        code = Path.cwd() / "code_under_test"
        (Path(tmp) / "sensor.c").write_text(SENSOR)
        binary = Path(tmp) / "sensor"
        subprocess.run(["cc", "-O0", "-I", str(code), "-o", str(binary), str(Path(tmp) / "sensor.c"),
                        str(code / "interpreter.c")], check=True)
        criteria = (code / "channel-291.txt").read_text().splitlines()
        done = subprocess.run([str(binary), str(code / "channel-291.txt")], capture_output=True)
        header = (code / "ipc_template.h").read_text()
    crashed = done.returncode < 0
    # The validator checked content against the 21 fields the definition promises.
    valid = len(criteria) == int(header.split("TEMPLATE_FIELDS")[1].split()[0])
    print(json.dumps({
        "failed_pct": 100.0 if crashed else 0.0, "series": [],
        "facts": {
            "crash": [done.returncode in (-signal.SIGSEGV, -signal.SIGBUS),
                      f"The process dies with {signal.Signals(-done.returncode).name}" if crashed
                      else "The process keeps running"],
            "validator": [valid, f"A validator that expects 21 fields accepts all {len(criteria)}"],
        },
    }))


main()
