import { buildSync } from 'esbuild';
import * as fs from 'node:fs';
import * as path from 'node:path';

const infraRoot = path.resolve(import.meta.dirname, '..');

export function bundleHandler(name: 'login' | 'backend'): string {
  const entry = path.join(infraRoot, 'handlers', name, 'src', 'index.ts');
  if (!fs.existsSync(entry)) {
    throw new Error(
      `Handler entry file is missing: ${entry}. Write handlers/${name}/src/index.ts before running cdk synth.`,
    );
  }
  const outDir = path.join(infraRoot, '.build', name);
  fs.rmSync(outDir, { recursive: true, force: true });
  fs.mkdirSync(outDir, { recursive: true });
  buildSync({
    entryPoints: [entry],
    outfile: path.join(outDir, 'index.js'),
    bundle: true,
    platform: 'node',
    target: 'node24',
    format: 'esm',
    minify: false,
    sourcemap: false,
    legalComments: 'none',
    banner: {
      js: "import { createRequire as __createRequire } from 'node:module'; const require = __createRequire(import.meta.url);",
    },
    logLevel: 'warning',
  });
  fs.writeFileSync(path.join(outDir, 'package.json'), '{"type":"module"}\n');
  return outDir;
}
