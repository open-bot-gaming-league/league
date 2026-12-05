# Marks on the sign-in pages (oauth/web.py)

Each file is the source's own, byte for byte; web.py inlines them (the
pages' Content-Security-Policy allows no image requests).

- `o13.svg`: the league's mark (O13), the same file as
  `poker/arena/cmd/ringtable/static/logo.svg` (test_signin_page.py checks
  they match). Original artwork made for the league.
- `google-signin-dark-square.svg`: from Google's pre-approved Sign in with
  Google assets, https://developers.google.com/static/identity/images/signin-assets.zip
  (sha256 ba884069e12093b06bcfd776915081254a7c95094b80d50be2c5dc6bac1c1da1),
  `Android + Web/SVG/Dark/Theme=Dark, Show text=No, Shape=Square, Platform=Android+Web.svg`.
  web.py shows its "G" (the file without its square button outline) on a
  button drawn to the dark theme of
  https://developers.google.com/identity/branding-guidelines (fill #131314,
  1 px #8E918F stroke, text #E3E3E3, 14/20 Google Sans Medium where the
  browser has it); the G's size, colours and shape are unchanged.

GitHub's button is text only: https://github.com/logos allows no use of
GitHub's marks without its written permission.

Google's "G" is Google's trademark, shown only on the button that signs in
with Google.
