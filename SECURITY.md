# Security policy

This page explains which versions of Pecunia receive security fixes, what counts as a security problem and how to
report one. The design of Pecunia's protections is described in
[docs/SECURITY-MODEL.md](docs/SECURITY-MODEL.md).

## Supported versions

Only the current stable release receives security fixes. Earlier experimental snapshots are not supported.

## Reporting a vulnerability

Report vulnerabilities through GitHub's private vulnerability reporting in the
[official repository](https://github.com/stelligera/pecunia). If that channel is unavailable, keep the details,
including any proof of concept, private until a secure reporting channel is available. Never disclose a suspected
vulnerability in a public issue, discussion or message.

When you report a problem, include:

- the version (shown in the interface footer) and the operating system and browser;
- the steps to reproduce it with **synthetic data only**;
- what an attacker could achieve, and under which conditions.

Never send real financial data, profiles, backups, bank statements or passwords.

## Scope

```mermaid
flowchart LR
  accTitle: Scope of security reports
  accDescr: In scope are attacks from other web pages, other local user accounts, untrusted bank files, backups and import templates, and anyone holding a copy of a protected profile. Out of scope are programs running under the same user account, administrators, and readers of unprotected profiles or unencrypted exports.
  subgraph In["In scope"]
    I1["Other web pages reaching the local server"]
    I2["Other local user accounts"]
    I3["Malicious bank files, backups or templates"]
    I4["Access to a protected profile file without its password"]
  end
  subgraph Out["Out of scope"]
    O1["Programs running under the same user account"]
    O2["Administrators and the operating system"]
    O3["Reading unprotected profiles or Excel exports"]
  end
```

Examples of problems in scope:

- a web page that can read data from, or send commands to, the local Pecunia server;
- another user of the same computer obtaining the instance token or profile data;
- a crafted CSV, XLSX, backup or template file that corrupts data, crashes the engine in an unsafe state or reads
  files it should not;
- a way to open a protected profile, or read its data, without the password;
- a change of financial data that the user did not confirm.

Behaviour that [docs/KNOWN-LIMITATIONS.md](docs/KNOWN-LIMITATIONS.md) already describes as a limit, such as the
readability of unprotected profiles and exports, is not a vulnerability.
