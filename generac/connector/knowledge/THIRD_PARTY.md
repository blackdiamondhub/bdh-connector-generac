# Third-party code

## binarydev/ha-generac (MIT)

`generac/connector/client.py` derives its Auth0 sign-in flow (PKCE, DPoP-bound
code exchange and refresh), the Mobile Link API routes and the property codes
from **binarydev/ha-generac**:

- Source: https://github.com/binarydev/ha-generac
- Version used: v0.5.7 (what the Sun Peaks Home Assistant runs), checked
  against commit `38f73c3` (VERSION 0.6.1).
- Licence: MIT.

The code was rewritten for `requests` and narrowed: no MFA code entry, no
automatic acceptance of the custom-prompt page, no retry of a sign-in step,
and a guarded transport that sends only four reviewed GETs to Mobile Link. No
code from it is copied verbatim.

```
MIT License

Copyright (c) 2025 binarydev

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Behaviour references (no code copied)

- openHAB Generac Mobile Link binding (EPL-2.0), PR #21859: the move to Auth0.
- The Mobile Link web app bundle (`app.js`), read once during discovery for the
  route names and enums in `vendor-notes.md`. Nothing from it is shipped.
