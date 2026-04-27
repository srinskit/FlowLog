import argparse
import json
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass
class BenchmarkSignature:
    program: str
    sip_mode: str
    dataset: str | None = None

    def __str__(self) -> str:
        parts = [self.program]
        if self.dataset is not None:
            parts.append(self.dataset)
        parts.append(self.sip_mode)
        return "-".join(parts)

import re

import pandas as pd
import psutil

RESULTS_CSV = Path("results.csv")


class Benchmark:
    def __init__(self, benchmark_spec: str):
        self._parse_spec(benchmark_spec)

    def _parse_spec(self, benchmark_spec: str) -> None:
        spec_path = Path(benchmark_spec).expanduser()
        if not spec_path.is_file():
            raise FileNotFoundError(f"Benchmark spec file not found: {spec_path}")

        with spec_path.open("r", encoding="utf-8") as handle:
            spec = json.load(handle)

        if not isinstance(spec, dict):
            raise ValueError("Benchmark spec must be a JSON object at the root level.")

        required_root_keys = {"workers", "sip_modes", "program_root", "dataset_root", "programs", "logs", "timeout", "run_alt_plans"}
        actual_root_keys = set(spec.keys())
        missing_root_keys = required_root_keys - actual_root_keys
        if missing_root_keys:
            raise ValueError(f"Missing root keys in benchmark spec: {sorted(missing_root_keys)}")

        extra_root_keys = actual_root_keys - required_root_keys
        if extra_root_keys:
            raise ValueError(f"Unexpected root keys in benchmark spec: {sorted(extra_root_keys)}")

        if not isinstance(spec["run_alt_plans"], bool):
            raise ValueError("'run_alt_plans' must be a boolean.")

        if not isinstance(spec["workers"], list):
            raise ValueError("'workers' must be a list.")
        if not isinstance(spec["sip_modes"], list):
            raise ValueError("'sip_modes' must be a list.")
        if not isinstance(spec["program_root"], str):
            raise ValueError("'program_root' must be a string.")
        if not isinstance(spec["dataset_root"], str):
            raise ValueError("'dataset_root' must be a string.")
        if not isinstance(spec["programs"], list):
            raise ValueError("'programs' must be a list.")
        if not isinstance(spec["logs"], str):
            raise ValueError("'logs' must be a string path.")
        if not isinstance(spec["timeout"], int) or spec["timeout"] <= 0:
            raise ValueError("'timeout' must be a positive integer.")

        programs = []
        for index, program in enumerate(spec["programs"], start=1):
            if not isinstance(program, dict):
                raise ValueError(f"Program entry at index {index} must be an object.")

            required_program_keys = {"name", "path", "dataset_dir", "datasets"}
            actual_program_keys = set(program.keys())
            missing_program_keys = required_program_keys - actual_program_keys
            if missing_program_keys:
                raise ValueError(
                    f"Missing keys in program entry at index {index}: {sorted(missing_program_keys)}"
                )

            allowed_program_keys = required_program_keys | {"exclude", "alt_plans"}
            extra_program_keys = actual_program_keys - allowed_program_keys
            if extra_program_keys:
                raise ValueError(
                    f"Unexpected keys in program entry at index {index}: {sorted(extra_program_keys)}"
                )

            if not isinstance(program["name"], str):
                raise ValueError(f"Program 'name' at index {index} must be a string.")
            if not isinstance(program["path"], str):
                raise ValueError(f"Program 'path' at index {index} must be a string.")
            if not isinstance(program["dataset_dir"], str):
                raise ValueError(f"Program 'dataset_dir' at index {index} must be a string.")
            if not isinstance(program["datasets"], list):
                raise ValueError(f"Program 'datasets' at index {index} must be a list.")
            if any(not isinstance(dataset, str) for dataset in program["datasets"]):
                raise ValueError(f"All entries in 'datasets' for program at index {index} must be strings.")

            exclude_value = program.get("exclude", False)
            if not isinstance(exclude_value, bool):
                raise ValueError(f"Program 'exclude' at index {index} must be a boolean if provided.")

            alt_plans = program.get("alt_plans", [])
            if not isinstance(alt_plans, list) or not all(isinstance(p, int) for p in alt_plans):
                raise ValueError(f"Program 'alt_plans' at index {index} must be a list of integers if provided.")

            programs.append(
                {
                    "name": program["name"],
                    "path": program["path"],
                    "dataset_dir": program["dataset_dir"],
                    "datasets": program["datasets"],
                    "exclude": exclude_value,
                    "alt_plans": alt_plans,
                }
            )

        self.workers = spec["workers"]
        self.timeout = spec["timeout"]
        self.run_alt_plans = spec["run_alt_plans"]
        self.sip_mode_map = self._compile_sip_mode_map(spec["sip_modes"])
        self.program_root = spec["program_root"]
        self.dataset_root = spec["dataset_root"]
        self.logs = spec["logs"]
        self.programs = programs

    def _compile_program(self, sig: BenchmarkSignature, program_path: str, dataset_path: str, options: list[str]) -> str:
        log_path = Path(self.logs) / f"{sig}_output.txt"
        cmd = ["../target/release/flowlog", program_path, "-o", "out", "-F", dataset_path, "-D", str(log_path), "--udf-file", "udf.rs"] + options
        try:
            subprocess.run(cmd, check=True)
        except subprocess.CalledProcessError as e:
            raise RuntimeError(f"flowlog compilation failed with exit code {e.returncode}: {program_path}") from e
        return "./out"
    
    def _compile_sip_mode_map(self, sip_modes: list[list[int] | None]) -> dict[str, list[str]]:
        mode_map = {}
        for sip in sip_modes:
            if sip == None:
                mode_map["sip_off"] = []
            elif sip == [0, 0]:
                mode_map["sip_on"] = ["--sip"]
            else:
                mode_map[f"sip_approx_{sip[0]}_{sip[1]}"] = ["--sip-approx", "--sip-approx-width", str(sip[1])]

        return mode_map

    def run(self) -> None:
        for program in self.programs:
            if program["exclude"]:
                continue

            program_name = program["name"]
            dataset_dir = program["dataset_dir"]
            program_rows = []

            plan_sets = [(0, program["path"])]
            if self.run_alt_plans:
                stem = Path(program["path"]).stem
                ext = Path(program["path"]).suffix
                plan_sets += [(v, f"{stem}_v{v}{ext}") for v in program["alt_plans"]]

            for plan_set, path in plan_sets:
                program_path = Path(self.program_root) / path
                for dataset in program["datasets"]:
                    dataset_path = Path(self.dataset_root) / dataset_dir / dataset
                    for sip_mode, sip_options in self.sip_mode_map.items():
                        sig = BenchmarkSignature(program_name, sip_mode, dataset)
                        exe = self._compile_program(sig, str(program_path), str(dataset_path), sip_options)
                        for workers in self.workers:
                            result = self._benchmark_exe(exe, sig, workers)
                            program_rows.append({
                                "program": sig.program,
                                "dataset": sig.dataset,
                                "sip_mode": sig.sip_mode,
                                "workers": workers,
                                "plan_set": plan_set,
                                "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                                "runtime": result["runtime"],
                                "peak_memory": result["memory"],
                                "ojis": result["ojis"],
                                "ojos": result["ojos"],
                                "status": result["status"],
                            })

            df = pd.DataFrame(program_rows)
            print(f"\n=== {program_name} ===")
            print(df.to_string(index=False))
            df.to_csv(RESULTS_CSV, mode="a", header=not RESULTS_CSV.exists(), index=False)
    
    def _benchmark_exe(self, exe: str, sig: BenchmarkSignature, workers: int) -> dict:
        log_path = Path(self.logs) / f"{sig}-w{workers}_run.txt"
        peak_memory = 0
        status = "complete"
        start = time.perf_counter()
        with log_path.open("w") as log_file:
            proc = psutil.Popen([exe, "-w", str(workers)], stdout=log_file, stderr=log_file)
            try:
                while proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE:
                    if time.perf_counter() - start > self.timeout:
                        proc.kill()
                        status = "timeout"
                        break
                    try:
                        all_procs = [proc] + proc.children(recursive=True)
                        peak_memory = max(peak_memory, sum(p.memory_info().rss for p in all_procs if p.is_running()))
                    except psutil.NoSuchProcess:
                        pass
                    time.sleep(0.05)
            finally:
                proc.wait()
                if status != "timeout" and proc.returncode != 0:
                    status = "dnf"
        runtime = time.perf_counter() - start
        ojos = self._parse_ojos(log_path)
        return {"runtime": runtime, "memory": peak_memory / 1024, "ojis": 0, "ojos": ojos, "status": status}

    @staticmethod
    def verify(df: pd.DataFrame) -> None:
        grouped = df.groupby(["program", "dataset"])["ojos"]
        mismatches = df[df[["program", "dataset"]].apply(
            lambda r: grouped.get_group((r["program"], r["dataset"])).nunique() > 1, axis=1
        )]
        if not mismatches.empty:
            print("ojos mismatch detected:")
            print(mismatches[["program", "dataset", "sip_mode", "ojos"]])

    def _parse_ojos(self, log_path: Path) -> int | None:
        pattern = re.compile(r"\[size\].*?size=(\d+)")
        with log_path.open("r", errors="replace") as f:
            for line in f:
                match = pattern.search(line)
                if match:
                    return int(match.group(1))
        return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--spec", default="bench_spec.json")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run")
    sub.add_parser("print")
    sub.add_parser("verify")
    sub.add_parser("migrate")
    args = parser.parse_args()

    if args.cmd == "run":
        Benchmark(args.spec).run()
    else:
        if not RESULTS_CSV.exists():
            print(f"No results found at {RESULTS_CSV}")
            return
        df = pd.read_csv(RESULTS_CSV)
        if args.cmd == "print":
            print(df.to_string())
        elif args.cmd == "verify":
            Benchmark.verify(df)
        elif args.cmd == "migrate":
            if "plan_set" not in df.columns:
                df["plan_set"] = 0
                df.to_csv(RESULTS_CSV, index=False)
                print("Migration complete.")
            else:
                print("Nothing to migrate.")

main()