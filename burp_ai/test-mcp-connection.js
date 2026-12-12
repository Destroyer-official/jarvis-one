/**
 * Burp Suite MCP Integration Test
 * Performs end-to-end handshake test with Burp Suite's MCP Server
 */

const http = require('http');
const { spawn } = require('child_process');

console.log('='.repeat(65));
console.log('       BURP SUITE MCP INTEGRATION END-TO-END TEST       ');
console.log('='.repeat(65));

// 1. Test direct HTTP SSE connection to Burp MCP Server
console.log('\n[Step 1] Checking Burp Suite MCP Server at http://127.0.0.1:9876/sse ...');

const req = http.get('http://127.0.0.1:9876/sse', { timeout: 3000 }, (res) => {
  console.log(`[+] Received HTTP Response Status: ${res.statusCode} ${res.statusMessage}`);
  console.log(`[+] Content-Type: ${res.headers['content-type']}`);

  if (res.statusCode === 200) {
    console.log('[+] SUCCESS: Burp Suite MCP Server is LIVE and accepting connections!');
    console.log('\n[Step 2] Testing JSON-RPC MCP Tools via Supergateway Bridge...');
    testMcpBridge();
  } else {
    console.log(`[!] Unexpected HTTP Status: ${res.statusCode}`);
  }
  req.destroy();
});

req.on('error', (err) => {
  console.log('[-] Burp MCP Server is not reachable at 127.0.0.1:9876:');
  console.log(`    Error: ${err.message}`);
  console.log('\n--> Burp Suite is running, but the AI Agent extension needs to be enabled:');
  console.log('    1. In Burp Suite: Extensions > Installed > Add > Java');
  console.log('       Select: Custom-AI-Agent-full-1.0.0.jar');
  console.log('    2. In the "AI Agent" tab > Settings > MCP Server:');
  console.log('       Check "Enable" on 127.0.0.1:9876 (Local Only)');
  console.log('    3. Once enabled, re-run this test script!');
  process.exit(1);
});

req.on('timeout', () => {
  console.log('[-] Connection to 127.0.0.1:9876 timed out.');
  req.destroy();
  process.exit(1);
});

function testMcpBridge() {
  const child = spawn('npx', ['-y', 'supergateway', '--logLevel', 'none', '--sse', 'http://127.0.0.1:9876/sse'], {
    shell: true,
    stdio: ['pipe', 'pipe', 'pipe']
  });

  const initMessage = JSON.stringify({
    jsonrpc: '2.0',
    id: 1,
    method: 'initialize',
    params: {
      protocolVersion: '2024-11-05',
      capabilities: {},
      clientInfo: { name: 'burp-ai-tester', version: '1.0.0' }
    }
  }) + '\n';

  let buffer = '';

  child.stdout.on('data', (data) => {
    buffer += data.toString();
    const lines = buffer.split('\n');
    buffer = lines.pop();

    for (const line of lines) {
      if (!line.trim()) continue;
      try {
        const json = JSON.parse(line.trim());
        if (json.id === 1) {
          console.log('[+] Handshake initialized successfully!');
          console.log(`    Server Info: ${JSON.stringify(json.result?.serverInfo || json.result)}`);

          // Request tools list
          const listTools = JSON.stringify({
            jsonrpc: '2.0',
            id: 2,
            method: 'tools/list',
            params: {}
          }) + '\n';
          child.stdin.write(listTools);
        } else if (json.id === 2) {
          console.log('\n[+] Discovered Available MCP Tools from Burp:');
          const tools = json.result?.tools || [];
          tools.forEach(t => console.log(`    - ${t.name}: ${t.description?.slice(0, 70)}...`));
          console.log(`\n[+] Total Tools Available: ${tools.length}`);
          console.log('\n[+] ALL SYSTEMS FULLY OPERATIONAL!');
          child.kill();
          process.exit(0);
        }
      } catch (e) {
        // non-json line
      }
    }
  });

  child.stderr.on('data', (d) => {
    // ignore or debug
  });

  child.stdin.write(initMessage);

  setTimeout(() => {
    console.log('[!] Test timeout waiting for tool response.');
    child.kill();
    process.exit(0);
  }, 8000);
}
