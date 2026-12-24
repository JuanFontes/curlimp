#!/usr/bin/env python3
"""Summarize one runtime job using only evidence available on its runner."""
import argparse
import json
import os
import re
import subprocess
import tempfile
import time


UNKNOWN = ('unknown', 'unknown')
STEPS = (
    re.compile(r'^\[(?:\S+ )?native-builder\s+\d+/\d+\] RUN sh scripts/build-engine\.sh '),
    re.compile(r'^\[(?:\S+ )?builder\s+\d+/\d+\] RUN cargo build --release --locked$'),
)


def layer_states(lines):
    """Read completed BuildKit vertices, ignoring interleaved command output."""
    states = [set() for _ in STEPS]
    for line in lines:
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(event, dict) or not isinstance(event.get('vertexes'), list):
            continue
        for vertex in event['vertexes']:
            if not isinstance(vertex, dict) or not vertex.get('completed'):
                continue
            if vertex.get('error') or vertex.get('skipped'):
                continue
            # BuildKit omits the cached field when false.
            cached = vertex.get('cached', False)
            if not isinstance(cached, bool) or not isinstance(vertex.get('name'), str):
                continue
            for step, outcomes in zip(STEPS, states):
                if step.match(vertex['name']):
                    outcomes.add('cached' if cached else 'built')
    return tuple(s.pop() if len(s) == 1 else 'unknown' for s in states)


def buildx_layers(builder, ref):
    # The action reports builder/node/record. Never fall back to the latest
    # record, which may belong to a later export or packaging build.
    parts = ref.split('/')
    if len(parts) != 3 or parts[0] != builder or not all(
            re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', part) for part in parts):
        return UNKNOWN
    try:
        # Buildx sends progress to stderr. Keep potentially large logs private.
        with tempfile.TemporaryFile() as history:
            subprocess.run(['docker', 'buildx', 'history', 'logs', '--builder', builder,
                            '--progress=rawjson', parts[2]], stdout=history,
                           stderr=subprocess.STDOUT, check=True, timeout=5)
            history.seek(0)
            return layer_states(history)
    except (OSError, subprocess.SubprocessError):
        return UNKNOWN


def cargo_state(path):
    """Report actual Cargo freshness even if an Actions cache was restored."""
    try:
        with open(path, encoding='utf-8') as log:
            states = [event.get('fresh') for event in map(json.loads, log)
                      if event.get('reason') == 'compiler-artifact'
                      and event['target']['name'] == 'curlimp' and event['target']['kind'] == ['bin']]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return 'unknown'
    if len(states) != 1 or not isinstance(states[0], bool):
        return 'unknown'
    return 'cached' if states[0] else 'built'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--platform', required=True, type=str.lower,
                        choices=('linux/amd64', 'linux/x64', 'linux/arm64', 'macos/arm64'))
    parser.add_argument('--result', required=True, choices=('success', 'failure', 'cancelled', 'skipped'))
    parser.add_argument('--started', required=True)
    parser.add_argument('--distribution', action='store_true')
    parser.add_argument('--native-cache', choices=('', 'verified', 'rebuilt'), default='')
    parser.add_argument('--cargo-log', default='')
    parser.add_argument('--builder', default='')
    parser.add_argument('--build-ref', default='')
    args = parser.parse_args()
    platform = args.platform.replace('linux/x64', 'linux/amd64')
    now = int(time.time())
    start = int(args.started) if re.fullmatch(r'\d{1,12}', args.started) else 0
    elapsed = f'{now - start}s' if 0 < start <= now else 'unknown'
    if args.distribution:
        native = rust = 'no compilation'
    elif platform == 'macos/arm64':
        native = args.native_cache or 'unknown'
        rust = cargo_state(args.cargo_log)
    else:
        native, rust = buildx_layers(args.builder, args.build_ref)
    summary = (f'### Runtime · {platform}\n\n'
               '| Result | Elapsed | Native engine | Rust release build |\n'
               '| --- | ---: | --- | --- |\n'
               f'| {args.result} | {elapsed} | {native} | {rust} |')
    print(summary)
    if path := os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(path, 'a', encoding='utf-8') as output:
            print(summary, file=output)


if __name__ == '__main__':
    main()
