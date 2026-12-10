# Security policy

SCI verifies signatures, timestamps, and archive contents from untrusted
sources. Please report anything that weakens those checks privately.

## Reporting a vulnerability

Use GitHub's private vulnerability reporting: open the repository's
[Security tab](https://github.com/sciscape/sci/security/advisories/new) and
choose **Report a vulnerability**. Do not open a public issue or pull request
for a suspected vulnerability.

Include, where you can:

- the affected component (`protocol/`, `python/`, `typescript/`) and version or commit;
- a minimal publication, record, or request that reproduces the problem;
- what the implementation accepted, rejected, or disclosed, and what you expected.

We aim to acknowledge a report within one week and will agree a disclosure
date with you before publishing a fix or advisory.

## Scope

In scope:

- a verifier accepting a publication, claim, revocation, or timestamp that the
  [protocol specification](protocol/README.md) requires it to reject;
- the Python and TypeScript implementations disagreeing on a security-relevant outcome;
- signing-key or credential exposure by the `sci` command;
- unsafe handling of untrusted input, such as ZIP extraction, path traversal,
  resource exhaustion, or requests to unintended hosts;
- flaws in the protocol design itself.

Out of scope: vulnerabilities in third-party hosts, indexes, or timestamp
authorities, and the content of individual publications.

## Supported versions

The protocol is at draft 0.1 and the packages are pre-1.0. Fixes are released
only for the latest `sci-protocol` release and the `main` branch.
