// The words on keys and dials in Onion Board's language (its /api/status says which one).
// bin/lang/<code>.json: English → translation; a missing one stays in English.
// (Names in the Stream Deck app and the settings panel follow Stream Deck's own language:
// de.json etc. next to the manifest, and ui/lang/.)
import { readFileSync } from "node:fs";

const files = new Map();

export function wordsFor(code) {
  const lang = /^[a-z]{2,3}(-[a-z0-9]{2,4})?$/i.test(code || "") ? code : "en";
  if (!files.has(lang)) {
    let words = {};
    try {
      words = JSON.parse(readFileSync(new URL(`lang/${lang}.json`, import.meta.url), "utf8"));
    } catch {
      // English, or a language the plugin doesn't have yet
    }
    files.set(lang, words);
  }
  return files.get(lang);
}

// `text` in those words, its {placeholders} filled in
export function say(words, text, values = {}) {
  const said = Object.hasOwn(words, text) ? words[text] : text;
  return said.replace(/\{(\w+)\}/g, (all, k) => (Object.hasOwn(values, k) ? String(values[k]) : all));
}
