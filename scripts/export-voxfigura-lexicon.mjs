/*
 * export-voxfigura-lexicon.mjs — 把推導器的字→IPA 導出成表格（給 VoxFigura BYOD 用）
 *
 * 用法：
 *   node tools/export-voxfigura-lexicon.mjs [推導器名] [輸出 .tsv]
 *   默认：架空_交州白話 → ..\voxfigura_交州白話.tsv
 *
 * 特性：
 *   - 走 廣韻.iter條目() 全字頭，不是文本裏抽的字
 *   - 一個字有幾個音韻地位就導出幾行（多音字不丟）
 *   - 上標調值數字 ¹²³⁴⁵ 轉成 IPA 五度調號 ˩˨˧˦˥（例：aj³³ → aj˧˧、fu⁴⁵ → fu˦˥）
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const deriverName = process.argv[2] || '架空_交州白話';
const outPath = process.argv[3] || path.join(ROOT, '..', `voxfigura_${deriverName.replace(/^架空_/, '')}.tsv`);

new Function(fs.readFileSync(path.join(ROOT, 'node_modules', 'tshet-uinh', 'index.js'), 'utf8'))();
const T = globalThis.TshetUinh;

const src = fs.readFileSync(path.join(ROOT, 'derivers', `${deriverName}.txt`), 'utf8');
const raw = new Function('TshetUinh', '選項', '音韻地位', '字頭', src).bind(undefined, T);

const TONE_MAP = { '¹': '˩', '²': '˨', '³': '˧', '⁴': '˦', '⁵': '˥', '⁰': '' };
const convTone = (s) => [...s].map(c => TONE_MAP[c] ?? c).join('');

function 描述(pos) {
  try { return [pos.母, pos.呼, pos.等, pos.類, pos.韻, pos.聲].filter(v => v != null && v !== '').join(''); }
  catch { return String(pos); }
}

const seen = new Set();
const rows = [];
let nEntry = 0, nBad = 0, multi = 0;
const perChar = new Map();

for (const e of T.資料.廣韻.iter條目()) {
  const ch = e.字頭 ?? e.字 ?? null;
  const pos = e.音韻地位;
  if (!ch || !pos) { nBad++; continue; }
  nEntry++;
  let ipa;
  try { ipa = raw({}, pos, ch); } catch (err) { nBad++; continue; }
  if (ipa == null || Array.isArray(ipa) || ipa === '') { nBad++; continue; }
  ipa = convTone(String(ipa).replace(/\s+/g, ' ').trim());
  const note = 描述(pos) + (e.反切 ? `｜${e.反切}` : '');
  const key = ch + '\u0000' + ipa;
  if (seen.has(key)) continue;
  seen.add(key);
  rows.push(`${ch}\t${ipa}\t${note}`);
  perChar.set(ch, (perChar.get(ch) || 0) + 1);
}
for (const n of perChar.values()) if (n > 1) multi++;

const tsv = '\u5b57\tIPA\t\u5099\u8a3b\n' + rows.join('\n') + '\n';
fs.writeFileSync(outPath, tsv, 'utf8');
console.log('entry:', nEntry, 'bad:', nBad, 'rows:', rows.length, 'chars:', perChar.size, 'multi:', multi);
console.log('out:', outPath);
