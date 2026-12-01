const PLANNED: Record<string, { phase: number; what: string }> = {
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
