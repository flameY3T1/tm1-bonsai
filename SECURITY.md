# Security

## Reporting a vulnerability

Please do not open a public issue. Use GitHub's private reporting instead:
**Security** tab of this repository, then **Report a vulnerability**.

Describe the problem with the synthetic model of `tests/fixture.py` where you
can. Do not send files, logs or screenshots of a real TM1 model, user names,
passwords or server addresses: the report should not become a leak itself.

There is no fixed response time. This is a prototype maintained in spare time.

## What counts

- Anything that lets the browser page (`python3 -m tm1files.gui`) be used by
  someone other than the person who started it: it listens on `127.0.0.1`
  only, checks the host header, needs JSON for every POST and a key per start.
- A run that changes or deletes files outside its target (`<target>`,
  `<target>.partial`, `<target>.old`, `tm1s.cfg` and `tm1s-log.properties`
  beside it with their temporary `.partial` files, and a missing
  `LoggingDirectory` right beside it), above all in the source.
- A run that copies something the documentation says it removes.

## Not a vulnerability

What a run leaves in the copy on purpose is listed in the README under
[Quick start](README.md#quick-start) and [Limits](README.md#limits): kept users
keep their passwords, ODBC processes keep DSN and credentials, text cells with a
deleted user's name stay, `tm1s.cfg` keeps `IPAddressV4` of the source. The
residue search at the end of every run names what it still finds.
