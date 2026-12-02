// `node --test tests/js/` runs this file: node (22 and later) does not look inside a folder given on
// the command line, it loads the folder as a module, which is its index.js. Every *.test.js here
// is loaded, so its tests run. `node --test tests/js/*.test.js` runs the same tests.
const fs = require("node:fs");
const path = require("node:path");

for (const name of fs.readdirSync(__dirname).filter((n) => n.endsWith(".test.js")).sort()) {
  require(path.join(__dirname, name));
}
