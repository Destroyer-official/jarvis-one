# Burp AI Agent — Battle-Tested Security Prompts

Use these prompts with your AI Agent (Antigravity, OpenCode, VS Code / Cline, Cursor, Claude Code) to perform high-yield, structured security testing through Burp Suite.

---

## 1. Passive Attack Surface & Route Discovery

### Discover API Endpoints & Routes from Proxy History
> "Using the Burp MCP tools, inspect the HTTP proxy history for in-scope hosts. Filter out all static assets (.css, .js, .png, .jpg, .svg, .woff, .ico). Extract and list all unique API endpoints, their HTTP methods, and parameter names. Highlight any unauthenticated routes."

### JavaScript Endpoint Extraction
> "Search Burp's proxy history for JavaScript files loaded by in-scope targets. Extract all referenced API paths, hidden endpoints (such as /admin, /internal, /v2, /debug), and any hardcoded credentials or API tokens."

---

## 2. Authorization & Access Control (IDOR / BOLA)

### IDOR Candidate Identification
> "Review proxy history for requests containing object identifiers in the URL or body (such as numeric IDs, UUIDs, account IDs, or usernames). List each candidate endpoint, the identifying parameter, and the authorization header used. Do not send active requests yet."

### Cross-Account Authorization Diffing
> "Compare the following two request IDs from proxy history (User A and User B). Identify whether object ID swapping is possible, and verify if role-based authorization or tenant separation headers are enforced."

---

## 3. Input Reflection & Injection Analysis

### Reflected Parameter Auditing
> "For each POST and GET request in proxy history with parameters, use `find_reflected` to detect if parameter values appear in the HTTP response body. Report endpoints where reflection occurs without HTML encoding or inside script/attribute contexts."

### SSRF & Webhook Parameter Mapping
> "Examine proxy history for parameters that accept URLs, domain names, IP addresses, or webhook destinations (e.g. `url=`, `redirect=`, `dest=`, `callback=`, `feed=`). Group them by host and recommend safe boundary test cases."

---

## 4. Authentication, Session & Token Analysis

### JWT Token Security Review
> "Find all Authorization headers or cookies in proxy history containing JWT tokens. Use `jwt_decode` to analyze their headers and payloads. Check for:
> 1. Weak algorithms (`none` or symmetric HMAC when asymmetric RSA is expected).
> 2. Missing expiration (`exp`) or excessively long validity.
> 3. Sensitive internal data stored unencrypted in claims."

### State-Changing CSRF Audit
> "Scan proxy history for state-changing requests (POST, PUT, DELETE, PATCH). Verify whether:
> 1. State changes rely solely on ambient cookies.
> 2. Antiforgery tokens (CSRF tokens) are absent or not validated.
> 3. `SameSite` cookie flags are set to `None` or absent."

---

## 5. Professional Bug Bounty Report Drafting

### HackerOne / Bugcrowd Triage Report Generator
> "Based on the evidence from request ID `<ID>` and response ID `<ID>` in Burp history, generate a comprehensive vulnerability report in markdown with the following sections:
> - **Title**: Standardized [CWE-XXX] Vulnerability Title
> - **Severity**: Rating with CVSS v3.1 vector calculation
> - **Vulnerability Classification**: CWE and OWASP Top 10 category
> - **Target**: Affected URL and parameter
> - **Summary**: Concise explanation of the vulnerability
> - **Steps to Reproduce**: Detailed, numbered reproduction steps with verbatim HTTP request and response
> - **Impact**: Practical business and security consequences
> - **Remediation**: Specific defensive coding and configuration recommendations"
