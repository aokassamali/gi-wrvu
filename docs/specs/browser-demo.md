# Try GI Log in the browser

**Goal.** A "Try GI Log" button on the GitHub page opens a web page where anyone can use the app with made-up cases. Nothing to download or sign up for.

**How it works.** The page runs the real app inside the visitor's browser, using Python compiled for browsers (Pyodide). There is no server and no copy of the app to keep in step: each release publishes the demo from the same code.

**Tested on 23 December 2026** with v0.13.0 in a throwaway page in Chromium. Ready in about 5.5 seconds from a local server after a download of about 10 MB. All 25 pages open, most in under 0.2 seconds. Adding and confirming a case and reloading the page work. Not yet tested in Safari or Firefox, or over a slow connection.

**Parts.**
- *Outer page:* the banner, the loading screen and a frame that shows the app. It owns everything below, so closing or reloading the tab ends the demo.
- *Worker:* runs Python and the app away from the screen, and answers one request at a time.
- *Service worker:* passes the frame's requests to the outer page that owns them. It stores nothing. Each tab has its own random address, so two open demos stay separate.
- *Adapter:* a small Python module that calls the app directly and moves its addresses under the site's folder.

**Out of scope.** The AI reader, sharing, updates, Medicare files, saving between visits, phone-first design, visitor counting of any kind.

## Rules
- Practice values only (1.00 wRVU per unit), labelled as such on every page. No fee schedule files and no code descriptions.
- Use the made-up cases in `sample/demo_cases.csv`: `review` rows wait on Review, `history` rows are repeated through the year as confirmed cases. Do not reuse `tests/golden`, which holds rewrites of a physician's examples. The app's own Try demo and tour switch to the same cases.
- Build the demo log when the page is published, and shift its dates to the visitor's today, so it opens quickly.
- Enough made-up confirmed cases across a contract year for Summary to look real, with a made-up contract.
- A banner across the top of every page, in a color nothing else uses, that stays in view while scrolling and can't be dismissed: "Demo. Everything here is made up: cases, wRVUs and pay." Under it, smaller: "Don't enter real patient information. Nothing leaves this browser tab, and it's gone when you close it." The loading screen shows the same words.
- After loading, no request leaves the page's own address. Serve Pyodide and its packages from the same site, pinned by version and SHA-256, with their licences.
- Buttons that make no sense in a demo (Quit, Sharing, Give feedback, Check for updates) are hidden, not broken.

## Milestones
1. **Runs in a page.** A build command makes a folder of static files. A loading screen shows progress. The site lives under `/gi-wrvu/`, so the app's addresses that start with `/` are moved there. Calls that use threads run directly. An old address, a second tab, an unsupported browser and a failed download each show a clear message. *Check:* in headless Chromium from a `/gi-wrvu/` folder: open all pages, add a case, answer a question, confirm, edit, delete, undo, reload, and use two tabs at once. No request to another address, no console errors.
2. **Worth showing.** The new cases and contract, the guided tour as the first thing offered, and a "Get GI Log" button to the install guide. *Check:* the tour finishes, Summary has data for every period, and it is readable at 390 px. Safari and Firefox checked by hand.
3. **On GitHub.** A workflow publishes the page from a release tag. README gets the button and one current screenshot near the top, with the technical detail moved lower. *Check:* the live page passes the milestone 1 test.

Build this after the simpler pages, so visitors see the new design. Turning on GitHub Pages makes the site public and needs the maintainer's OK.
