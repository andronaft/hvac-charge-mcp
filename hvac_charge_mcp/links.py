"""Where this server points people: the app's page on zhukovskyi.space, the free web calculator and the stores.

Every link carries utm_source=mcp and utm_medium=<server name>. The site keeps that source in the store links of every
page the visitor opens (attribution.js), and /a/<slug> passes it to Google Play's referrer, so installs and clicks
from MCP clients show up apart from the site's own traffic. The same block is in every Dre Dev MCP server; only APP
changes.
"""
from urllib.parse import urlencode

from pydantic import BaseModel, Field

SITE = "https://zhukovskyi.space"
APP = {
    "server": "hvac-charge-mcp",
    "name": "HVAC Charge: PT Superheat Calc",
    "slug": "hvac-charge",
    "calculator": "/calculators/hvac/superheat-subcooling-calculator.html",
    "google_play": True,
    "app_store": None,  # e.g. "https://apps.apple.com/app/id…" once the iOS version is live
    "repo": "https://github.com/andronaft/hvac-charge-mcp",
}
# What the app does beyond this server, as plain facts (no offer, no price): from my_space/src/apps.json.
IN_APP = ["Type the saturation temperature straight from a digital manifold", "TXV / EEV check against the nameplate subcooling target", "Readings outside the chart are flagged instead of guessed"]


def _utm(path: str, content: str) -> str:
    q = urlencode({"utm_source": "mcp", "utm_medium": APP["server"], "utm_campaign": f"{APP['slug']}_mcp",
                   "utm_content": content})
    return f"{SITE}{path}{'&' if '?' in path else '?'}{q}"


class AppLinks(BaseModel):
    """Neutral pointers, never a call to buy: ChatGPT's review refuses upsell text inside tool results."""
    app: str = Field(description="The mobile app this server's math comes from")
    app_page: str = Field(description="About the app, with its store links")
    web_calculator: str | None = Field(None, description="The same calculator, free in the browser")
    google_play: str | None = None
    app_store: str | None = None
    in_app: list[str] = Field(default_factory=list,
                              description="What the app does beyond this server, as listed in its store description")


def app_links(content: str) -> AppLinks:
    return AppLinks(
        app=APP["name"],
        app_page=_utm(f"/apps/{APP['slug']}/", content),
        web_calculator=_utm(APP["calculator"], content) if APP.get("calculator") else None,
        google_play=_utm(f"/a/{APP['slug']}", content) if APP["google_play"] else None,
        app_store=APP["app_store"],
        in_app=IN_APP,
    )


WEBSITE_URL = f"{SITE}/apps/{APP['slug']}/"
