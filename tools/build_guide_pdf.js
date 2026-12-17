// Builds assets/Panasonic-Toolbox-User-Guide.pdf from guide.html (A4, layout from the page's own @page rules).
// Run: NODE_PATH=<global node_modules with playwright> node tools/build_guide_pdf.js
const path = require('path');
const { chromium } = require('playwright');
(async () => {
  const root = path.resolve(__dirname, '..');
  const b = await chromium.launch(); const p = await b.newPage();
  await p.goto('file://' + path.join(root, 'guide.html'), { waitUntil: 'networkidle' });
  await p.emulateMedia({ media: 'print' });
  await p.pdf({ path: path.join(root, 'assets', 'Panasonic-Toolbox-User-Guide.pdf'), preferCSSPageSize: true, printBackground: true });
  await b.close();
})();
