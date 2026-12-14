/**
 * A dependency-free test harness for the web app's pure logic (lib/, the
 * stream controller). Test files call `test()`; `src/test/run-tests.mjs`
 * bundles every `*.test.ts` with esbuild (already installed with Vite) and
 * runs them in Node:
 *
 *     cd frontend && node src/test/run-tests.mjs
 *
 * Kept free of Node types so the files type-check with the app (`tsc --noEmit`).
 */

type TestFn = () => void | Promise<void>

interface Registered {
  name: string
  fn: TestFn
}

const registry: Registered[] = []
let suite = ''

/** Group the following tests under a heading (just a name prefix). */
export function describe(name: string, body: () => void): void {
  const previous = suite
  suite = previous ? `${previous} › ${name}` : name
  try {
    body()
  } finally {
    suite = previous
  }
}

export function test(name: string, fn: TestFn): void {
  registry.push({ name: suite ? `${suite} › ${name}` : name, fn })
}

export class AssertionError extends Error {}

function show(value: unknown): string {
  try {
    return JSON.stringify(value)
  } catch {
    return String(value)
  }
}

export function assert(condition: unknown, message = 'expected a truthy value'): asserts condition {
  if (!condition) throw new AssertionError(message)
}

export function equal<T>(actual: T, expected: T, message = ''): void {
  if (!Object.is(actual, expected)) {
    throw new AssertionError(`${message ? `${message}: ` : ''}expected ${show(expected)}, got ${show(actual)}`)
  }
}

function deepEqualValues(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true
  if (typeof a !== 'object' || typeof b !== 'object' || a === null || b === null) return false
  if (Array.isArray(a) !== Array.isArray(b)) return false
  const keysA = Object.keys(a as object)
  const keysB = Object.keys(b as object)
  if (keysA.length !== keysB.length) return false
  return keysA.every((key) =>
    deepEqualValues((a as Record<string, unknown>)[key], (b as Record<string, unknown>)[key]))
}

export function deepEqual(actual: unknown, expected: unknown, message = ''): void {
  if (!deepEqualValues(actual, expected)) {
    throw new AssertionError(`${message ? `${message}: ` : ''}expected ${show(expected)}, got ${show(actual)}`)
  }
}

export interface RunResult {
  passed: number
  failed: string[]
}

/** Run every registered test in order; prints PASS/FAIL lines like the project's Python suites. */
export async function runAll(log: (line: string) => void = console.log): Promise<RunResult> {
  const failed: string[] = []
  let passed = 0
  for (const { name, fn } of registry) {
    try {
      await fn()
      passed += 1
      log(`PASS ${name}`)
    } catch (error) {
      failed.push(name)
      log(`FAIL ${name}  [${error instanceof Error ? error.message : String(error)}]`)
    }
  }
  log(`\n${passed} passed, ${failed.length} failed`)
  return { passed, failed }
}
