import esbuild from 'esbuild';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const srcDir = path.join(__dirname, 'src');
const outHtml = path.resolve(__dirname, '..', 'server', 'app.html');

const jsResult = await esbuild.build({
  entryPoints: [path.join(srcDir, 'main.ts')],
  bundle: true,
  minify: true,
  format: 'iife',
  target: 'es2020',
  write: false,
});

const cssText = fs.readFileSync(path.join(srcDir, 'styles.css'), 'utf8');
const htmlTemplate = fs.readFileSync(path.join(srcDir, 'index.html'), 'utf8');
const jsText = jsResult.outputFiles[0].text;

// Use function replacement to avoid '$' pattern interpretation in String.prototype.replace
const finalHtml = htmlTemplate
  .replace('/*__INLINE_CSS__*/', () => cssText)
  .replace('/*__INLINE_JS__*/', () => jsText);

fs.mkdirSync(path.dirname(outHtml), { recursive: true });
fs.writeFileSync(outHtml, finalHtml, 'utf8');
console.log(`Built ${outHtml} (${Buffer.byteLength(finalHtml, 'utf8')} bytes)`);
