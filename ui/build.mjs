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
// Use the same offline pose sprite in the live dashboard and its illustrated showcase.
const showcase = fs.readFileSync(path.resolve(__dirname, '../assets/lulu-showcase.svg'), 'utf8');
const sprite = showcase.match(/<defs id="lulu-art">[\s\S]*?<\/defs>/)?.[0];
if (!sprite) throw new Error('Missing Lulu pose sprite in assets/lulu-showcase.svg');
const finalHtml = htmlTemplate
  .replace('<!--__LULU_ART__-->', () => sprite)
  .replace('/*__INLINE_CSS__*/', () => cssText)
  .replace('/*__INLINE_JS__*/', () => jsText);

fs.mkdirSync(path.dirname(outHtml), { recursive: true });
fs.writeFileSync(outHtml, finalHtml, 'utf8');
console.log(`Built ${outHtml} (${Buffer.byteLength(finalHtml, 'utf8')} bytes)`);
