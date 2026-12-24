# Player Inventory Parser

[![ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/esmeray_6)

This is a simple .sqm (Arma 3 mission file) file parser that outputs player inventory contents in a readable format, utilizing the Flask framework for a web interface.

Both binarized and plain-text `mission.sqm` files are supported; no Arma 3 Tools install is needed.

The packaged app checks GitHub for a newer release when it starts and offers to install it from the start page. Set `SQM_PARSER_NO_UPDATE_CHECK=1` to turn this off.
