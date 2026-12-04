[Русский](CONTRIBUTING.md) · **English**

# Contributing

Thank you for your interest in the project! Fixes and suggestions are accepted via issues and pull requests.

## License of contributions

By submitting changes, you agree that they are distributed under the same terms as the project, namely the
[MIT](LICENSE) license.

## Before submitting

* Run the tests of the projects you changed: `make test` in the project directory (the list is in
  [README.en.md](README.en.md#tests)). For `weather-db-client`: `python3 tests/test_client.py`.
* Do not add passwords, tokens, real e-mail addresses or the contents of `/etc/*.conf` to the repository.
  In examples, use `example.com` and addresses from private networks.
* Language: documentation is written in Russian and English (keep both versions in sync when changing either);
  code comments are written in Russian, as in the rest of the project.
* When you fix a program's behavior, update its README (and the protocol, if it is affected).

## Header of a new file

Every source file begins with a header (a `/* … */` comment for C/Kotlin, `#` for the rest):

```
Program:   <program name>
File:      <file name>
Created:   <YYYY-MM-DD>

Copyright (C) <year> <author name>
SPDX-License-Identifier: MIT
```


If you make a substantial contribution, also add your own line `Copyright (C) <year> <your name>` to the header.
