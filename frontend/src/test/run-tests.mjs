#!/usr/bin/env node
/**
 * Runs the web app's unit tests: every `src/**\/*.test.ts` file.
 *
 *     cd frontend && node src/test/run-tests.mjs
 *
 * The tests are bundled with esbuild (installed with Vite, so no extra
 * dependency) into one ES module in the OS temp folder and run in Node
 * (18 or later).
 * Exits non-zero on any failure.
 */
import { mkdtempSync, readdirSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, relative, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

import { build } from 'esbuild'

const SRC = resolve(dirname(fileURLToPath(import.meta.url)), '..')

function findTests(directory) {
  return readdirSync(directory).flatMap((name) => {
    const path = join(directory, name)
    if (statSync(path).isDirectory()) return name === 'node_modules' ? [] : findTests(path)
    return name.endsWith('.test.ts') ? [path] : []
  })
}

const files = findTests(SRC).sort()
if (files.length === 0) {
  console.error('No *.test.ts files found under', SRC)
  process.exit(1)
}

const toImport = (path) => `./${relative(SRC, path).split('\\').join('/')}`
const entry = [
  ...files.map((path) => `import ${JSON.stringify(toImport(path))}`),
  `export { runAll } from './test/harness.ts'`,
].join('\n')

const outDir = mkdtempSync(join(tmpdir(), 'web-tests-'))
const outFile = join(outDir, 'tests.mjs')
try {
  await build({
    stdin: { contents: entry, resolveDir: SRC, sourcefile: 'tests-entry.ts', loader: 'ts' },
    bundle: true,
    format: 'esm',
    // Bundle the app's own (browser) builds of its dependencies, as Vite does;
    // nothing under test touches the DOM at import time.
    platform: 'browser',
    target: 'es2020',
    outfile: outFile,
    sourcemap: 'inline',
    logLevel: 'warning',
  })
  writeFileSync(join(outDir, 'package.json'), '{"type":"module"}')
  console.log(`Running ${files.length} test file(s)\n`)
  const { runAll } = await import(pathToFileURL(outFile).href)
  const result = await runAll()
  process.exitCode = result.failed.length ? 1 : 0
} finally {
  rmSync(outDir, { recursive: true, force: true })
}
