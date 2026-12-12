const fs = require('fs');
const path = require('path');

const BASE_DIR = path.join(__dirname, '../../../Research_Papers');
const OUTPUT = path.join(__dirname, 'sample_extracts.json');

// Use built-in Buffer reading to detect PDF metadata without pdf-parse
// Read first 2000 bytes of each PDF to get title/abstract hints from raw text
function extractRawText(pdfPath) {
    try {
        const data = fs.readFileSync(pdfPath);
        // Convert to string and extract readable ASCII text fragments
        let text = '';
        for (let i = 0; i < Math.min(data.length, 50000); i++) {
            const c = data[i];
            if (c >= 32 && c <= 126) text += String.fromCharCode(c);
            else text += ' ';
        }
        // Clean up excessive whitespace
        text = text.replace(/\s+/g, ' ');
        return text.substring(0, 3000);
    } catch(e) {
        return '';
    }
}

// Target the 2024-2026 papers from all vaults - sample key ones
const TARGET_PAPERS = [
    { vault: 'v25', folder: 'Paper_24-1220' },
    { vault: 'v25', folder: 'Paper_24-0739' },
    { vault: 'v25', folder: 'Paper_24-0677' },
    { vault: 'v25', folder: 'Paper_24-0511' },
    { vault: 'v25', folder: 'Paper_24-0400' },
    { vault: 'v25', folder: 'Paper_24-0313' },
    { vault: 'v25', folder: 'Paper_24-0248' },
    { vault: 'v25', folder: 'Paper_24-0196' },
    { vault: 'v26', folder: 'Paper_25-1751' },
    { vault: 'v26', folder: 'Paper_25-1654' },
    { vault: 'v26', folder: 'Paper_25-1383' },
    { vault: 'v26', folder: 'Paper_25-1380' },
    { vault: 'v26', folder: 'Paper_25-1243' },
    { vault: 'v26', folder: 'Paper_25-1161' },
    { vault: 'v26', folder: 'Paper_25-1130' },
    { vault: 'v26', folder: 'Paper_25-1089' },
    { vault: 'v26', folder: 'Paper_25-0763' },
    { vault: 'v26', folder: 'Paper_25-0677' },
    { vault: 'v26', folder: 'Paper_25-0657' },
    { vault: 'v26', folder: 'Paper_25-0613' },
    { vault: 'v26', folder: 'Paper_25-0544' },
    { vault: 'v26', folder: 'Paper_25-0512' },
    { vault: 'v26', folder: 'Paper_25-0500' },
    { vault: 'v26', folder: 'Paper_25-0485' },
    { vault: 'v27', folder: 'Paper_25-2745' },
    { vault: 'v27', folder: 'Paper_25-1557' },
    { vault: 'v27', folder: 'Paper_25-1214' },
    { vault: 'v27', folder: 'Paper_25-1106' },
    { vault: 'v27', folder: 'Paper_25-1024' },
    { vault: 'v27', folder: 'Paper_25-1017' },
    { vault: 'v27', folder: 'Paper_25-0989' },
    { vault: 'v27', folder: 'Paper_25-0899' },
    { vault: 'v27', folder: 'Paper_25-0858' },
    { vault: 'v27', folder: 'Paper_25-0746' },
    { vault: 'v27', folder: 'Paper_25-0668' },
    { vault: 'v27', folder: 'Paper_25-0549' },
    { vault: 'v27', folder: 'Paper_25-0458' },
    { vault: 'v27', folder: 'Paper_25-0376' },
];

let extracts = [];
for (const t of TARGET_PAPERS) {
    const pPath = path.join(BASE_DIR, t.vault, t.folder);
    if (!fs.existsSync(pPath)) continue;
    const pdfs = fs.readdirSync(pPath).filter(f => f.endsWith('.pdf'));
    if (pdfs.length === 0) continue;
    const pdfPath = path.join(pPath, pdfs[0]);
    const rawText = extractRawText(pdfPath);
    
    // Try to find keywords in the raw text
    const lc = rawText.toLowerCase();
    extracts.push({
        id: t.folder,
        vault: t.vault,
        rawSnippet: rawText.substring(0, 600),
        hasLLM: lc.includes('language model') || lc.includes('llm') || lc.includes('transformer'),
        hasReasoning: lc.includes('reasoning') || lc.includes('chain-of-thought') || lc.includes('cot'),
        hasMath: lc.includes('theorem') || lc.includes('proof') || lc.includes('formal'),
        hasAgent: lc.includes('agent') || lc.includes('multi-agent') || lc.includes('planning'),
        hasRL: lc.includes('reinforcement') || lc.includes('reward') || lc.includes('rlhf'),
        hasCalibration: lc.includes('calibrat') || lc.includes('uncertain') || lc.includes('confidence'),
        hasMultimodal: lc.includes('multimodal') || lc.includes('vision') || lc.includes('image'),
        hasEfficiency: lc.includes('efficient') || lc.includes('compress') || lc.includes('pruning') || lc.includes('quantiz'),
        hasSafety: lc.includes('safety') || lc.includes('alignment') || lc.includes('jailbreak'),
        hasMoE: lc.includes('mixture of experts') || lc.includes('moe') || lc.includes('sparse'),
    });
}

fs.writeFileSync(OUTPUT, JSON.stringify(extracts, null, 2));
console.log(`Extracted metadata from ${extracts.length} papers`);
console.log('\n--- TOPIC FREQUENCY ---');
const topics = ['hasLLM','hasReasoning','hasMath','hasAgent','hasRL','hasCalibration','hasMultimodal','hasEfficiency','hasSafety','hasMoE'];
for (const t of topics) {
    const count = extracts.filter(e => e[t]).length;
    console.log(`${t}: ${count}/${extracts.length}`);
}
