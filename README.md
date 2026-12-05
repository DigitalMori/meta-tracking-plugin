# ZenShop Meta Pixel & Conversions API plugin

Measures Facebook and Instagram ads for [ZenShop](https://github.com/DigitalMori/ZenShop): Meta Pixel in the browser and purchases sent server-side.

## Events

| Event | Sent by |
|---|---|
| PageView, ViewContent, AddToCart, InitiateCheckout | Pixel, in the browser |
| Purchase | Server (Conversions API), when an online order moves to Processing |

## Privacy

- Nothing loads or is stored before the visitor accepts marketing cookies.
- A Purchase is sent only for signed-in customers who gave that consent. Withdrawing it deletes the stored browser ids.
- Personal data is sent as SHA-256 hashes. Browser ids, IP address and user agent are sent as they are, as the API requires.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| Meta Pixel ID | empty | Dataset id from Events Manager. |
| Conversions API access token | empty | From Events Manager > Settings. Stored encrypted. |
| Test event code | empty | Used only by the **Send test event** button. |
| Browser events (Pixel) | on |  |
| Server events (Conversions API) | on |  |
| Graph API version | `v24.0` |  |

## Backoffice

The **Meta events** page (permission `meta_tracking:manage`) lists the events, retries them and sends a test event. Failed deliveries are retried with increasing delays.

## Install

Copy this repository to `app/plugins/meta_tracking` of a ZenShop checkout, then enable the plugin from the **Plugins** page and fill in its settings.

## Tests

The tests in `tests/` use ZenShop's fixtures: copy this repository to `app/plugins/meta_tracking` of a ZenShop checkout (a copy, not a symlink: the core refuses plugin folders outside `app/plugins`), then run from the ZenShop folder:

```bash
ENVIRONMENT=development python -m pytest -p tests.conftest <path to this repository>/tests
```

## License

GNU Affero General Public License v3.0 (see [LICENSE](LICENSE)), the same as ZenShop.
