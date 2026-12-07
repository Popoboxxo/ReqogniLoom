// @vitest-environment node
/**
 * #2129 — one-way ratchet for TypeScript errors in the frontend test tree.
 *
 * No gate type-checked test files: `tsconfig.build.json` excludes
 * `*.test.*`/`*.spec.*`, Vitest only transpiles, and the CI `lint` job ran the
 * build program. `tsconfig.test.json` closes that hole, but it starts with 124
 * real errors in 57 files, so switching the gate on unconditionally would mean
 * turning CI red for a pre-existing backlog.
 *
 * This ratchet is the honest middle: the committed baseline
 * (`typecheck-test-ratchet.baseline.json`) records the error count **per file**,
 * and the gate fails only when the test tree gets *worse* —
 *
 *   - a file that grows past its recorded count, or
 *   - a file that is not in the baseline at all and has errors.
 *
 * An improvement never fails (it only prints a "lower the baseline" notice):
 * the point of a ratchet is to let the backlog shrink file by file without
 * letting it grow. The brand-new-file rule is what keeps 124 from being a
 * licence to add a 125th error in a new file.
 *
 * The total is a second, independent ceiling and is enforced the way the shared
 * ratchet contract (#1103 / REQ-193, `ratchet-framework.ts`) requires: a
 * re-baseline may keep it or lower it, never raise it.
 *
 * Re-baseline deliberately (writes the committed file in place):
 *
 *   TYPECHECK_TEST_REBASELINE=1 npm run typecheck:test
 *
 * Point the variable at a path to write a candidate file instead. An unset
 * variable is a normal, read-only run.
 *
 * Measurement is `tsc --noEmit -p tsconfig.test.json` in a child process, so the
 * gate measures exactly what a developer gets from
 * `npm run typecheck:test:raw` — there is no second, drifting definition of
 * "the error count".
 *
 * A ratchet is only as good as the stability of what it measures, so the
 * measurement was verified before the baseline was committed: three consecutive
 * runs over the same tree produced byte-identical output (same per-file
 * histogram, same total, identical md5). tsc is deterministic here — there is no
 * incremental cache in this program and no timing-dependent output.
 *
 * Why this file is excluded from `npm run test`
 * --------------------------------------------
 * It shells out to a full `tsc` (~100 s here) and pins a core while it runs. The
 * suite runs in a 2-worker jsdom pool (`maxWorkers: 2`, a deliberate
 * anti-flake setting), so one worker blocked on the compiler starves the other:
 * running the whole suite with this file collected made
 * `mermaidSanitizeRoundtrip.test.ts` time out at 5 s, a test that passes alone.
 * A gate must not destabilise the 460 files around it, so `npm run test` skips
 * this file (`--exclude`) and the measurement runs where it belongs — as its own
 * step: `npm run typecheck:test`. Do not re-add it to the suite without giving
 * it an isolated pool.
 */
import { spawnSync } from "node:child_process";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

import { assertCeilingNotRaised } from "./ratchet-framework";

/** The frontend project root: vitest runs with it as cwd (see vite.config.ts). */
const PROJECT_ROOT = process.cwd();

const BASELINE_PATH = join(PROJECT_ROOT, "src", "test", "typecheck-test-ratchet.baseline.json");

const TSCONFIG_NAME = "tsconfig.test.json";

const REBASELINE_ENV_VAR = "TYPECHECK_TEST_REBASELINE";

/**
 * The total at gate time, hard-coded on purpose.
 *
 * The baseline file is editable, so `total: 124` alone would let a widening be
 * hidden by editing one number in the same commit that introduced it. This
 * constant is the second lock (#2129, same shape as the `explicit-any` ratchet's
 * `INITIAL_CEILING`): the recorded total may fall below it, never rise above it.
 * Lower this constant when the backlog shrinks; never raise it.
 */
const GATE_TIME_TOTAL = 124;

/** Generous: a cold `tsc` over the whole test tree takes well under a minute. */
const MEASURE_TIMEOUT_MS = 300_000;

/**
 * One diagnostic head, e.g. `src/a.test.tsx(12,7): error TS2322: ...`.
 *
 * TypeScript prints the explanation of a diagnostic on the following,
 * indented lines; anchoring at column 0 is what keeps those continuations out
 * of the count. A path may contain spaces, so the file group is lazy rather
 * than `[^(]+`.
 */
const DIAGNOSTIC_LINE = /^(?<file>.+?)\(\d+,\d+\): error TS\d+:/;

/** One file's baseline entry. */
export interface FileCounts {
  readonly [file: string]: number;
}

/** The committed baseline document. */
export interface BaselineFile {
  readonly version: number;
  readonly recordedAt: string;
  readonly recordedBy: string;
  readonly total: number;
  readonly files: FileCounts;
}

/** The measured state of the test tree. */
export interface Measurement {
  /** Error count per file, zero-count files omitted. */
  readonly files: FileCounts;
  /** Sum over `files`. */
  readonly total: number;
  /** Number of files that carry at least one error. */
  readonly fileCount: number;
}

/** How a measurement differs from the baseline, in the ratchet's terms. */
export interface Comparison {
  /** Files that now carry more errors than the baseline allows. */
  readonly grown: readonly { file: string; measured: number; allowed: number }[];
  /** Files absent from the baseline that now carry errors. */
  readonly appeared: readonly { file: string; measured: number }[];
  /** Files that now carry fewer errors than recorded. Never a failure. */
  readonly shrunk: readonly { file: string; measured: number; allowed: number }[];
}

/** Normalise a reported path so Windows separators cannot split a file in two. */
function normalisePath(file: string): string {
  return file.replace(/\\/g, "/").trim();
}

/**
 * Turn `tsc` output into a per-file histogram.
 *
 * Exported so the parsing rules can be tested on a fixture instead of only on
 * whatever the real tree happens to produce today.
 */
export function parseDiagnostics(output: string): Measurement {
  const counts: Record<string, number> = {};
  for (const line of output.split(/\r?\n/)) {
    const match = DIAGNOSTIC_LINE.exec(line);
    if (match?.groups?.file === undefined) continue;
    const file = normalisePath(match.groups.file);
    counts[file] = (counts[file] ?? 0) + 1;
  }
  const total = Object.values(counts).reduce((sum, n) => sum + n, 0);
  return { files: counts, total, fileCount: Object.keys(counts).length };
}

/**
 * Classify a measurement against a baseline.
 *
 * Pure, and the whole policy of the ratchet lives here — that is what makes it
 * testable with a constructed case instead of by breaking a real file.
 */
export function compareToBaseline(measured: Measurement, baseline: BaselineFile): Comparison {
  const grown: { file: string; measured: number; allowed: number }[] = [];
  const appeared: { file: string; measured: number }[] = [];
  const shrunk: { file: string; measured: number; allowed: number }[] = [];
  for (const [file, count] of Object.entries(measured.files).sort()) {
    const allowed = baseline.files[file];
    if (allowed === undefined) {
      appeared.push({ file, measured: count });
    } else if (count > allowed) {
      grown.push({ file, measured: count, allowed });
    } else if (count < allowed) {
      shrunk.push({ file, measured: count, allowed });
    }
  }
  // A baselined file that stopped being reported is a shrink to zero; it is
  // listed so the notice can name it, never as a failure.
  for (const [file, allowed] of Object.entries(baseline.files).sort()) {
    if (measured.files[file] === undefined) {
      shrunk.push({ file, measured: 0, allowed });
    }
  }
  return { grown, appeared, shrunk };
}

/** True when the comparison contains no worsening at all. */
export function isClean(comparison: Comparison): boolean {
  return comparison.grown.length === 0 && comparison.appeared.length === 0;
}

/** A human-readable account of everything that got worse. */
export function describeWorsening(comparison: Comparison, baseline: BaselineFile): string {
  const lines: string[] = [];
  if (comparison.grown.length > 0) {
    lines.push("files with more errors than the baseline allows:");
    for (const entry of comparison.grown) {
      lines.push(
        `  ${entry.file}: ${entry.measured} (baseline ${entry.allowed}, ` +
          `+${entry.measured - entry.allowed})`
      );
    }
  }
  if (comparison.appeared.length > 0) {
    lines.push("files that are not in the baseline and already have errors:");
    for (const entry of comparison.appeared) {
      lines.push(`  ${entry.file}: ${entry.measured} (baseline 0)`);
    }
  }
  return (
    `${lines.join("\n")}\n\n` +
    `The test tree has ${comparison.grown.length + comparison.appeared.length} ` +
    "worsened file(s) against the #2129 baseline " +
    `(${baseline.total} errors / ${Object.keys(baseline.files).length} files).\n` +
    "Fix the new type error(s) — that is what this ratchet is for. If the " +
    "widening is deliberate, re-baseline and say why in the commit message:\n" +
    `    ${REBASELINE_ENV_VAR}=1 npm run typecheck:test`
  );
}

/** Where a re-baseline writes, or null for a normal run. */
export function resolveRebaselineTarget(
  raw: string | undefined,
  committedPath: string
): string | null {
  const value = (raw ?? "").trim();
  if (value === "") return null;
  if (["1", "true", "yes"].includes(value.toLowerCase())) return committedPath;
  return value;
}

/**
 * Run the test program and histogram its diagnostics.
 *
 * `spawnSync` (not `execFileSync`) because a non-zero exit is the *expected*
 * outcome here: `tsc` exits 2 whenever there are errors, and there are always
 * errors until the backlog reaches zero.
 */
export function measureTestProgram(): Measurement {
  const tsc = join(PROJECT_ROOT, "node_modules", "typescript", "bin", "tsc");
  const result = spawnSync(process.execPath, [tsc, "--noEmit", "-p", TSCONFIG_NAME], {
    cwd: PROJECT_ROOT,
    encoding: "utf8",
    timeout: MEASURE_TIMEOUT_MS,
  });
  if (result.error !== undefined && result.error !== null) {
    throw new Error(`could not run "tsc --noEmit -p ${TSCONFIG_NAME}": ${result.error.message}`);
  }
  const output = `${result.stdout ?? ""}${result.stderr ?? ""}`;
  // Exit 0 means "clean"; exit 2 means "diagnostics". Anything else is tsc
  // failing to run (bad config, missing file), which must not be mistaken for
  // "zero errors" — that would silently disarm the gate.
  if (result.status !== 0 && result.status !== 2) {
    throw new Error(
      `"tsc --noEmit -p ${TSCONFIG_NAME}" failed with exit code ` +
        `${String(result.status)} instead of reporting diagnostics:\n${output}`
    );
  }
  return parseDiagnostics(output);
}

/** Read the committed baseline. */
function loadBaseline(): BaselineFile {
  return JSON.parse(readFileSync(BASELINE_PATH, "utf-8")) as BaselineFile;
}

/** Render a baseline document in the committed shape. */
function renderBaseline(measured: Measurement, recordedAt: string): string {
  const document: BaselineFile = {
    version: 1,
    recordedAt,
    recordedBy: `npx tsc --noEmit -p ${TSCONFIG_NAME}`,
    total: measured.total,
    files: Object.fromEntries(Object.entries(measured.files).sort(([a], [b]) => (a < b ? -1 : 1))),
  };
  return `${JSON.stringify(document, null, 2)}\n`;
}

// ---------------------------------------------------------------------------
// Policy — pure functions, no compiler involved.
// ---------------------------------------------------------------------------

describe("typecheck-test ratchet policy (#2129)", () => {
  const baseline: BaselineFile = {
    version: 1,
    recordedAt: "2026-11-29",
    recordedBy: "fixture",
    total: 5,
    files: { "src/a.test.ts": 3, "src/b.test.tsx": 2 },
  };

  const measurement = (files: FileCounts): Measurement => ({
    files,
    total: Object.values(files).reduce((sum, n) => sum + n, 0),
    fileCount: Object.keys(files).length,
  });

  it("accepts an unchanged tree", () => {
    const comparison = compareToBaseline(
      measurement({ "src/a.test.ts": 3, "src/b.test.tsx": 2 }),
      baseline
    );
    expect(comparison).toEqual({ grown: [], appeared: [], shrunk: [] });
    expect(isClean(comparison)).toBe(true);
  });

  it("goes red when one file gains an error", () => {
    const comparison = compareToBaseline(
      measurement({ "src/a.test.ts": 4, "src/b.test.tsx": 2 }),
      baseline
    );
    expect(comparison.grown).toEqual([{ file: "src/a.test.ts", measured: 4, allowed: 3 }]);
    expect(isClean(comparison)).toBe(false);
    expect(describeWorsening(comparison, baseline)).toContain("src/a.test.ts: 4 (baseline 3, +1)");
  });

  it("goes red when a brand-new file arrives with errors", () => {
    const comparison = compareToBaseline(
      measurement({ "src/a.test.ts": 3, "src/b.test.tsx": 2, "src/c.test.ts": 1 }),
      baseline
    );
    expect(comparison.appeared).toEqual([{ file: "src/c.test.ts", measured: 1 }]);
    expect(isClean(comparison)).toBe(false);
    expect(describeWorsening(comparison, baseline)).toContain("src/c.test.ts: 1 (baseline 0)");
  });

  it("stays green when a file improves, and names it", () => {
    const comparison = compareToBaseline(
      measurement({ "src/a.test.ts": 1, "src/b.test.tsx": 2 }),
      baseline
    );
    expect(isClean(comparison)).toBe(true);
    expect(comparison.shrunk).toEqual([{ file: "src/a.test.ts", measured: 1, allowed: 3 }]);
  });

  it("stays green when a file is fixed completely", () => {
    const comparison = compareToBaseline(measurement({ "src/b.test.tsx": 2 }), baseline);
    expect(isClean(comparison)).toBe(true);
    expect(comparison.shrunk).toEqual([{ file: "src/a.test.ts", measured: 0, allowed: 3 }]);
  });

  it("refuses a re-baseline that raises the total ceiling", () => {
    expect(() => assertCeilingNotRaised("typecheck-test", 124, 125, true)).toThrow(
      /refusing to raise the "typecheck-test" baseline from 124 to 125/
    );
  });

  it("allows the bootstrap run that creates a missing baseline", () => {
    expect(() => assertCeilingNotRaised("typecheck-test", 124, 125, false)).not.toThrow();
  });

  it("allows a re-baseline that lowers the ceiling", () => {
    expect(() => assertCeilingNotRaised("typecheck-test", 124, 100, true)).not.toThrow();
  });

  it("treats an unset re-baseline variable as a read-only run", () => {
    expect(resolveRebaselineTarget(undefined, BASELINE_PATH)).toBeNull();
    expect(resolveRebaselineTarget("  ", BASELINE_PATH)).toBeNull();
    expect(resolveRebaselineTarget("1", BASELINE_PATH)).toBe(BASELINE_PATH);
    expect(resolveRebaselineTarget("/tmp/x.json", BASELINE_PATH)).toBe("/tmp/x.json");
  });

  it("counts one error per diagnostic, not per explanation line", () => {
    const output = [
      "src/a.test.ts(12,7): error TS2322: Type 'string' is not assignable.",
      "  Type 'string' is not assignable to type 'number'.",
      "    The expected type comes from property 'x'.",
      "src/a.test.ts(20,3): error TS2345: Argument of type 'A' …",
      "src/dir with space/b.test.tsx(1,1): error TS6133: 'React' is declared but never read.",
      "",
    ].join("\n");
    const measured = parseDiagnostics(output);
    expect(measured.files).toEqual({
      "src/a.test.ts": 2,
      "src/dir with space/b.test.tsx": 1,
    });
    expect(measured.total).toBe(3);
    expect(measured.fileCount).toBe(2);
  });
});

// ---------------------------------------------------------------------------
// The gate — measures the real tree.
// ---------------------------------------------------------------------------

describe("typecheck-test ratchet (#2129)", () => {
  const measured = measureTestProgram();
  const rebaselineTarget = resolveRebaselineTarget(process.env[REBASELINE_ENV_VAR], BASELINE_PATH);

  if (rebaselineTarget !== null) {
    // Bootstrap is the one case where the ceiling may rise: without it the gate
    // could never be installed on a tree that already has errors. A missing
    // baseline file therefore means "no recorded ceiling", not "no baseline
    // file, so fail".
    const baselineExists = existsSync(BASELINE_PATH);
    assertCeilingNotRaised(
      "typecheck-test",
      baselineExists ? loadBaseline().total : 0,
      measured.total,
      baselineExists
    );
    writeFileSync(
      rebaselineTarget,
      renderBaseline(measured, new Date().toISOString().slice(0, 10)),
      "utf-8"
    );
  }

  it(
    "is measurable at all",
    () => {
      // A measurement of zero errors would mean the program silently stopped
      // covering the test tree — the failure mode this whole gate exists to
      // prevent. Until the backlog is emptied, a zero is a broken gate.
      expect(measured.fileCount).toBeGreaterThan(0);
    },
    MEASURE_TIMEOUT_MS
  );

  it(
    "has not worsened against the committed per-file baseline",
    () => {
      const baseline = loadBaseline();
      const comparison = compareToBaseline(measured, baseline);
      expect(isClean(comparison), describeWorsening(comparison, baseline)).toBe(true);
    },
    MEASURE_TIMEOUT_MS
  );

  it(
    "does not exceed the committed total",
    () => {
      const baseline = loadBaseline();
      expect(measured.total).toBeLessThanOrEqual(baseline.total);
    },
    MEASURE_TIMEOUT_MS
  );

  it(
    "never records a total above the gate-time value",
    () => {
      // A baseline is a contract with the future, and the JSON is just text. This
      // pins the recorded ceiling to the number that was measured when the gate
      // landed, so "re-baseline until it is green" cannot absorb a regression.
      expect(loadBaseline().total).toBeLessThanOrEqual(GATE_TIME_TOTAL);
    },
    MEASURE_TIMEOUT_MS
  );

  it(
    "would notice a baseline entry that no longer reproduces",
    () => {
      // Guards the opposite direction: if the baseline keeps an entry for a file
      // that is already clean, the recorded number is a claim nobody checks. The
      // gate does not fail on it (that is an improvement), but it must be visible.
      const baseline = loadBaseline();
      const comparison = compareToBaseline(measured, baseline);
      if (comparison.shrunk.length > 0) {
        const stale = comparison.shrunk
          .map((e) => `  ${e.file}: baseline ${e.allowed}, now ${e.measured}`)
          .join("\n");
        console.info(
          `typecheck-test baseline can be lowered for ${comparison.shrunk.length} ` +
            `file(s) — re-baseline with ${REBASELINE_ENV_VAR}=1 npm run typecheck:test:\n${stale}`
        );
      }
      expect(Array.isArray(comparison.shrunk)).toBe(true);
    },
    MEASURE_TIMEOUT_MS
  );
});
