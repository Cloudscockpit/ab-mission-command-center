// Operation classification for route-contract section 2.2 / 2.3.
//   main      : main-pool token in Authorization and X-Edge-Auth
//   pod       : Pod ID token in Authorization, main-pool token in X-Edge-Auth
//   anonymous : the three sign-in operations, sent with no token
export type OpClass = "main" | "pod" | "anonymous";

const MAIN_OPS = new Set([
  "auth_me",
  "pods_getmypods",
  "pods_createexchangecode",
  "pods_consumeexchangecode",
  "assistprofile_getmyprofile",
]);
const ANON_OPS = new Set(["auth_login", "auth_exchangesocialsessionkey", "auth_refreshtoken"]);

const NAME_START = /[_A-Za-z]/;
const NAME_PART = /[_0-9A-Za-z]/;

/** Root field names of every query or mutation in `doc`; null when the document is not understood
 *  (subscriptions, fragment spreads at the root, unbalanced input). */
export function rootFields(doc: string): string[] | null {
  const out: string[] = [];
  let i = 0;
  let depth = 0;
  let paren = 0;
  let kind: "op" | "fragment" | null = null; // what the next depth-0 '{' opens
  let prevColon = false;
  let afterAt = false;
  let sawBrace = false;
  const n = doc.length;
  while (i < n) {
    const c = doc[i]!;
    if (c === "#") {
      while (i < n && doc[i] !== "\n") i++;
      continue;
    }
    if (c === '"') {
      if (doc.startsWith('"""', i)) {
        const end = doc.indexOf('"""', i + 3);
        if (end < 0) return null;
        i = end + 3;
      } else {
        i++;
        while (i < n && doc[i] !== '"') {
          if (doc[i] === "\\") i++;
          i++;
        }
        i++;
      }
      continue;
    }
    if (c === "(") { paren++; i++; continue; }
    if (c === ")") { paren--; if (paren < 0) return null; i++; continue; }
    if (paren > 0) { i++; continue; }
    if (c === "{") {
      if (depth === 0) {
        if (kind === null) kind = "op"; // anonymous query shorthand
        sawBrace = true;
      }
      depth++;
      i++;
      continue;
    }
    if (c === "}") {
      depth--;
      if (depth < 0) return null;
      if (depth === 0) kind = null;
      i++;
      continue;
    }
    if (c === "." && doc.startsWith("...", i)) {
      if (depth === 1 && kind === "op") return null;
      i += 3;
      continue;
    }
    if (c === ":") { prevColon = true; i++; continue; }
    if (c === "@") { afterAt = true; i++; continue; }
    if (NAME_START.test(c)) {
      let j = i + 1;
      while (j < n && NAME_PART.test(doc[j]!)) j++;
      const name = doc.slice(i, j);
      i = j;
      if (afterAt) { afterAt = false; continue; }
      if (depth === 0) {
        if (name === "fragment") kind = "fragment";
        else if (name === "query" || name === "mutation") kind = "op";
        else if (name === "subscription") return null;
        continue;
      }
      if (depth === 1 && kind === "op") {
        // Look ahead: `alias: field` means this name is an alias.
        let k = i;
        while (k < n && /[\s,]/.test(doc[k]!)) k++;
        if (doc[k] === ":" && !prevColon) continue;
        out.push(name);
      }
      prevColon = false;
      continue;
    }
    if (!/[\s,]/.test(c)) prevColon = false;
    i++;
  }
  if (depth !== 0 || paren !== 0 || !sawBrace) return null;
  return out;
}

/** Classify a document. Returns null when it mixes classes or cannot be parsed. */
export function classify(doc: string): OpClass | null {
  const fields = rootFields(doc);
  if (!fields || fields.length === 0) return null;
  let cls: OpClass | null = null;
  for (const f of fields) {
    const lower = f.toLowerCase();
    const c: OpClass = ANON_OPS.has(lower) ? "anonymous" : MAIN_OPS.has(lower) ? "main" : "pod";
    if (cls !== null && cls !== c) return null;
    cls = c;
  }
  return cls;
}
