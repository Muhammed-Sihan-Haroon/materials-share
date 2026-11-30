/* Materials Share: interactive labs that live in this site under lab/<name>/.
 * To add another lab, copy its folder into lab/ and add an entry here.
 * Each mode is opened as <path>#<mode>; "" opens the lab's own menu.
 */
window.LABS = [
  {
    id: "networking",
    title: "Foundry Hub Networking Lab",
    path: "lab/networking/",
    about: "Clients and servers, wired vs wireless, and wireless technologies (Tasks 1–4), set in a fictional community tech hub.",
    modes: [
      { k: "", t: "Main menu", d: "Students choose the mode themselves." },
      { k: "sim", t: "Network Simulation", d: "Teams of 3–4, one laptop each. Three rounds with incidents. About 2 hours." },
      { k: "live", t: "Red vs Blue Live", d: "Two teams on two laptops, playing at the same time. About 60 minutes." },
      { k: "projector", t: "Red vs Blue Projector", d: "One shared screen, teams take turns. About 45 minutes." },
    ],
    console: "lecturer.html",
  },
];
window.labUrl = function (lab, mode) {
  return lab.path + (mode ? "#" + mode : "");
};
