// Shared helpers for tests/demo (Node only).
const fs = require("fs"), path = require("path"), zlib = require("zlib");
const Router = require("./router.js");
const ROOT = path.resolve(__dirname, "..");

function stripComments(s) { // remove // line comments outside strings
  let out = "", inStr = false;
  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    if (inStr) { out += c; if (c === "\\") out += s[++i]; else if (c === '"') inStr = false; continue; }
    if (c === '"') { inStr = true; out += c; continue; }
    if (c === "/" && s[i + 1] === "/") { while (i < s.length && s[i] !== "\n") i++; out += "\n"; continue; }
    out += c;
  }
  return out;
}
function loadArea() { return JSON.parse(stripComments(fs.readFileSync(path.join(ROOT, "area.json"), "utf8"))); }
function loadCoast() { return JSON.parse(fs.readFileSync(path.join(ROOT, "coastline.json"), "utf8")); }
function latestFixture() {
  const dir = path.join(__dirname, "fixtures");
  const f = fs.readdirSync(dir).filter(x => /^grid_.*\.json\.gz$/.test(x)).sort().pop();
  return f ? JSON.parse(zlib.gunzipSync(fs.readFileSync(path.join(dir, f)))) : null;
}
module.exports = { Router, loadArea, loadCoast, latestFixture, stripComments };
