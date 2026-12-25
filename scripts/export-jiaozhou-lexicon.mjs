/*
 * export-jiaozhou-lexicon.mjs —— 交州白話 字→IPA 字典（VoxFigura BYOD 用）
 *
 *   node scripts/export-jiaozhou-lexicon.mjs [輸出 .tsv]
 *   預設輸出：../voxfigura_交州白話.tsv
 *
 * 規格（依 2026-12-26 要求）：
 *   - 推導器選項：擦音塞化 = 心邪母&書常船母（兩組都勾）、送氣清音擦化 = true、拼音化 = false
 *     （即「不要用預設選項，擦化的兩個選項都勾」）
 *   - 舊版推導器在濁上/去/入調值前寫了小上標 ˀ；新推導器已把 ˀ 去掉。
 *     這裏把 ˀ 一律寫成普通 ʔ，且當前推導器輸出的 21/35 調（= 舊版帶 ˀ 的調類）也在調號前補普通 ʔ。
 *   - 上標調值數字 ¹²³⁴⁵ 轉成五度調號 ˩˨˧˦˥
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const WS = path.resolve(ROOT, '..');
const outPath = process.argv[2] || path.join(WS, 'voxfigura_交州白話.tsv');

const tu = path.join(ROOT, 'node_modules', 'tshet-uinh', 'index.js');
const tuMain = path.join(WS, 'NewIPATTS-main', 'node_modules', 'tshet-uinh', 'index.js');
new Function(fs.readFileSync(fs.existsSync(tu) ? tu : tuMain, 'utf8'))();
const T = globalThis.TshetUinh;

const deriverCands = [
  path.join(ROOT, 'dist', 'voxfigura-local', 'data', 'derivers', '架空_交州白話.txt'),
  path.join(WS, 'NewIPATTS-main', 'derivers', '架空_交州白話.txt'),
];
const deriverFile = deriverCands.find(p => fs.existsSync(p));
if (!deriverFile) throw new Error('找不到 架空_交州白話.txt');
const src = fs.readFileSync(deriverFile, 'utf8');
const raw = new Function('TshetUinh', '選項', '音韻地位', '字頭', src).bind(undefined, T);

const OPTIONS = {
  擦音塞化: '心邪母&書常船母',
  送氣清音擦化: true,
  拼音化: false,
};

const TONE_MAP = { '¹': '˩', '²': '˨', '³': '˧', '⁴': '˦', '⁵': '˥', '⁰': '' };
const convTone = (s) => [...s].map(c => TONE_MAP[c] ?? c).join('');

/* 小上標 ˀ → 普通 ʔ；當前推導器已去掉 ˀ 的 21/35 調（濁上/去/入）也補上 ʔ */
function fixGlottal(ipa) {
  let s = String(ipa).replace(/\s+/g, ' ').trim().replace(/\u02c0/g, '\u0294');
  if (!/[\u0294]/.test(s) && /(?:\u00b2\u00b9|\u00b3\u2075)$/.test(s)) {
    s = s.replace(/([\u00b2\u00b9\u00b3\u2075]+)$/, '\u0294$1');
  }
  return convTone(s);
}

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
  try { ipa = raw(OPTIONS, pos, ch); } catch (err) { nBad++; continue; }
  if (ipa == null || Array.isArray(ipa) || ipa === '') { nBad++; continue; }
  ipa = fixGlottal(ipa);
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
console.log('deriver:', deriverFile);
console.log('options:', JSON.stringify(OPTIONS));
console.log('entry:', nEntry, 'bad:', nBad, 'rows:', rows.length, 'chars:', perChar.size, 'multi:', multi);
console.log('out:', outPath);
