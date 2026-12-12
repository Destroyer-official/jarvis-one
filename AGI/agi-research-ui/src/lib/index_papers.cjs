const fs = require('fs');
const path = require('path');

const BASE_DIR = path.join(__dirname, '../../../Research_Papers');
const OUTPUT = path.join(__dirname, 'paper_index.json');

let papers = [];
const versions = fs.readdirSync(BASE_DIR);
for (const v of versions) {
    if (!v.startsWith('v')) continue;
    const vPath = path.join(BASE_DIR, v);
    for (const p of fs.readdirSync(vPath)) {
        if (!p.startsWith('Paper_')) continue;
        const pPath = path.join(vPath, p);
        const files = fs.readdirSync(pPath);
        const pdfFiles = files.filter(f => f.endsWith('.pdf'));
        const txtFiles = files.filter(f => f.endsWith('.txt'));
        let codeLink = null;
        for (const t of txtFiles) {
            const content = fs.readFileSync(path.join(pPath, t), 'utf-8');
            codeLink = content.trim();
        }
        papers.push({ folder: p, vault: v, pdfFiles, codeLink });
    }
}
fs.writeFileSync(OUTPUT, JSON.stringify(papers, null, 2));
console.log(`Indexed ${papers.length} papers`);
