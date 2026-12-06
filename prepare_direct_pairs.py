import argparse
import csv
import json
from datetime import datetime, timezone
from itertools import combinations
from pathlib import Path

from pair_review import make_pairs
from prepare_pairs import shoot_split

def preference_cycles(edges):
    nodes = sorted({digest for edge in edges for digest in edge})
    return sum(((a, b) in edges and (b, c) in edges and (c, a) in edges) or
               ((a, c) in edges and (c, b) in edges and (b, a) in edges)
               for a, b, c in combinations(nodes, 3))

def read_votes(shoot, report, votes, max_opponents):
    payload = json.loads(Path(votes).read_text(encoding="utf-8"))
    if (payload.get("schema_version") != 1 or payload.get("method") != "direct_pair_choice"
            or not isinstance(payload.get("rows"), list)):
        raise ValueError(f"{shoot}: unsupported direct-votes file")
    orientation_seed = payload.get("orientation_seed")
    pairing = payload.get("pairing", "leader")
    if pairing not in {"leader", "all"}:
        raise ValueError(f"{shoot}: invalid pairing method")
    if orientation_seed is not None and (isinstance(orientation_seed, bool)
                                         or not isinstance(orientation_seed, int)
                                         or abs(orientation_seed) > 2**53 - 1):
        raise ValueError(f"{shoot}: invalid orientation seed")
    pairs = make_pairs(Path(report), max_opponents, orientation_seed, pairing)
    expected = {pair["id"]: pair for pair in pairs}
    choices = {}
    for row in payload["rows"]:
        if not isinstance(row, dict):
            raise ValueError(f"{shoot}: malformed vote row")
        pair = expected.get(row.get("id"))
        choice = row.get("choice")
        if (pair is None or row["id"] in choices or row.get("group") != pair["group"]
                or row.get("left_sha256") != pair["left"]["sha256"]
                or row.get("right_sha256") != pair["right"]["sha256"]
                or choice not in {"", "left", "right", "tie", "unsure"}
                or not isinstance(row.get("reviewed_at"), str)):
            raise ValueError(f"{shoot}: votes do not match the report")
        choices[row["id"]] = choice
    if set(choices) != set(expected):
        raise ValueError(f"{shoot}: votes do not cover every comparison")
    return pairs, choices, orientation_seed, pairing

def prepare(shoots, validation_share=0.2, seed=42, max_opponents=4):
    if not 0 <= validation_share < 1:
        raise ValueError("Validation share must be at least 0 and below 1")
    if not 1 <= max_opponents <= 20:
        raise ValueError("Choose 1 to 20 opponents per group")
    if not shoots or len({shoot for shoot, _, _ in shoots}) != len(shoots):
        raise ValueError("Choose distinct shoot IDs")
    result = []
    splits = {}
    image_splits = {}
    counts = {choice: 0 for choice in ("left", "right", "tie", "unsure", "")}
    orientation_seeds = {}
    pairing_methods = {}
    preference_edges = {}
    for shoot, report, votes in shoots:
        if not shoot.strip():
            raise ValueError("Shoot ID cannot be empty")
        split = shoot_split(shoot, validation_share, seed)
        splits[shoot] = split
        with (Path(report) / "manifest.csv").open(encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream):
                previous = image_splits.setdefault(row["sha256"], split)
                if previous != split:
                    raise ValueError("An identical image appears in both train and validation shoots")
        pairs, choices, orientation_seed, pairing = read_votes(shoot, report, votes, max_opponents)
        orientation_seeds[shoot] = orientation_seed
        pairing_methods[shoot] = pairing
        for pair in pairs:
            choice = choices[pair["id"]]
            counts[choice] += 1
            if choice not in {"left", "right"}:
                continue
            preferred = pair[choice]
            other = pair["right" if choice == "left" else "left"]
            preference_edges.setdefault((shoot, pair["group"]), set()).add(
                (preferred["sha256"], other["sha256"]))
            result.append({"shoot": shoot, "split": split, "group": pair["group"],
                           "preferred_file": preferred["file"],
                           "preferred_sha256": preferred["sha256"],
                           "other_file": other["file"],
                           "other_sha256": other["sha256"]})
    cycle_groups = [{"shoot": shoot, "group": group, "cycles": count}
                    for (shoot, group), edges in preference_edges.items()
                    if (count := preference_cycles(edges))]
    return {"schema_version": 1, "method": "direct_pair_choice",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "validation_share": validation_share, "seed": seed,
            "max_opponents": max_opponents, "shoot_splits": splits,
            "orientation_seeds": orientation_seeds, "pairing_methods": pairing_methods,
            "intransitive_triads": sum(row["cycles"] for row in cycle_groups),
            "cycle_groups": cycle_groups,
            "vote_counts": counts,
            "train_pairs": sum(pair["split"] == "train" for pair in result),
            "validation_pairs": sum(pair["split"] == "validation" for pair in result),
            "pairs": result}

def main():
    parser = argparse.ArgumentParser(description="Prepare direct photo votes for the local ranker.")
    parser.add_argument("--shoot", nargs=3, action="append", metavar=("ID", "REPORT", "VOTES"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--validation-share", type=float, default=0.2)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--max-opponents", type=int, default=4)
    args = parser.parse_args()
    output = args.output.resolve()
    repo = Path(__file__).resolve().parent
    if output.is_relative_to(repo) and not any(output.is_relative_to(repo / name)
                                               for name in ("data", "outputs")):
        parser.error("Save vote-derived pairs under ignored data/ or outputs/, or outside this repo")
    if output.exists():
        parser.error("Choose a new output path to preserve earlier pairs")
    try:
        result = prepare(args.shoot, args.validation_share, args.seed, args.max_opponents)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f"{error}\n")
    cycles = result["intransitive_triads"]
    print(f"{result['train_pairs']} train and {result['validation_pairs']} validation pairs; "
          f"{cycles} preference {'cycle' if cycles == 1 else 'cycles'} to review: {output}")

if __name__ == "__main__":
    main()
