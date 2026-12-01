const PLANNED: Record<string, { phase: number; what: string }> = {
  map: { phase: 5, what: 'Maps pulled from your adventure PDF with pins, a party marker that follows the narration, and DM-only layers.' },
  adventure: { phase: 3, what: 'Your uploaded adventure, parsed into chapters, locations, encounters and NPCs, with "where are we" and "what’s likely next".' },
  world: { phase: 6, what: 'An auto-built wiki of every NPC and place the party has met, with secrets and voice notes.' },
  gen: { phase: 6, what: 'One-keystroke names, shops, taverns, loot and rumours, seeded from the current location.' },
};

export default function Placeholder({ tab }: { tab: string }) {
  const p = PLANNED[tab];
  return (
    <div className="placeholder">
      <h2>Coming in Phase {p?.phase ?? '?'}</h2>
      <p>{p?.what}</p>
    </div>
  );
}
