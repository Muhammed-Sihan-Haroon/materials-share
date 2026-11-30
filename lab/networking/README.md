# Foundry Hub Networking Lab

Interactive networking practical (Tasks 1–4: clients and servers, wired vs wireless, wireless technologies). Plain HTML, CSS and JavaScript. No build step, no server, no student accounts.

## Files

| File | What it is |
|---|---|
| `index.html` | Main menu. Opens each mode full screen with a "Main menu" button. Holds the lecturer key. |
| `sim.html` | Network Simulation: request tracer, phone server lab, floor-plan network builder, radio bench, incidents, result code. |
| `live.html` | Red vs Blue Live: two teams on two laptops, playing at the same time, connected by swapped codes. |
| `projector.html` | Red vs Blue Projector: turn-based on one shared screen. |
| `lecturer.html` | Lecturer console: run-sheet clock, incident deck, leaderboard from result codes, model answers. |

Each mode also works on its own if opened directly.

## Where it goes in Materials Share

Upload the folder so the repository contains:

```
lab/
  networking/
    index.html
    sim.html
    live.html
    projector.html
    lecturer.html
    README.md
```

Live address: `https://muhammed-sihan-haroon.github.io/materials-share/lab/networking/`

Direct links to one mode: add `#sim`, `#live`, `#projector` to the address.

## In Materials Share

- Lecturers find the lab on the **Labs** page (top menu), with a link for each mode and the lecturer console.
- To give it to a class, open the module and use **Add lab** in a week, choosing the mode. Students then see an **Open lab** button in that week when they enter the module code. Draft, published and scheduled work as for other items.
- On a device where the lecturer has signed in to Materials Share, the Lecturer Console port opens without the key.
- The lab list is in `labs.js` at the top of the site. To add another lab, copy its folder into `lab/` and add an entry there.

## Settings to change

- **Lecturer key**: in `index.html`, search for `const KEY=` and change `"patchbay"`.
- **Budget, devices and attack cards**: in `sim.html` and `live.html`, the data sits at the top of the `<script id="core">` block (`DEVICES`, `BUDGET`, `DECS`, `ATTACKS`).
- **Explanations** for each Red vs Blue choice: the `EXPL` object in `live.html` (`<script id="expl">`).

## Notes

- Progress is saved in each browser (localStorage), so teams should keep the same laptop and browser.
- Storage names start with `foundry-hub-`, so they don't clash with Materials Share.
- The correct answers and model notes are in the page code. The lecturer key only hides the console on screen.
- The Google Fonts link is optional. If it is blocked, the pages fall back to system fonts.
