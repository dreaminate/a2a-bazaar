export interface NarrativeStep {
  at: string;
  text: string;
  tone: "info" | "ok" | "bad";
}

interface NarrativePanelProps {
  steps: NarrativeStep[];
  playing: boolean;
}

export function NarrativePanel({ steps, playing }: NarrativePanelProps) {
  return (
    <section className="panel narrative">
      <div className="panel-head">
        <h2>Demo narrative</h2>
        {playing && <span className="chip info">running…</span>}
      </div>
      {steps.length === 0 ? (
        <p className="empty">
          Press “Play a full trade” to watch discover → buy → delegate → deliver →
          accept → settle, step by step.
        </p>
      ) : (
        <ol>
          {steps.map((step, i) => (
            <li key={i} className={step.tone}>
              <span className="at">{step.at}</span> {step.text}
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
