import { useCallback, useEffect, useState } from "react";
import { api, Proposal } from "./api";
import { Icon } from "./Icon";
import { ProposalCard } from "./Proposals";
import { useProjects } from "./ProjectSelect";

type Props = { onOpenConversation: (id: string) => void; onAuthError: (err: unknown) => void };

// Tasks pal found in chats after they went quiet. Nothing is added until the owner presses Add (S6).
export default function SuggestedTasks({ onOpenConversation, onAuthError }: Props) {
  const [items, setItems] = useState<Proposal[]>([]);
  const [done, setDone] = useState("");
  const projects = useProjects();

  const load = useCallback(() => {
    api.suggestedTasks().then(setItems).catch(onAuthError);
  }, [onAuthError]);

  useEffect(() => {
    load();
    const t = setInterval(load, 60_000);
    return () => clearInterval(t);
  }, [load]);

  if (items.length === 0 && !done) return null;

  return (
    <div className="panel attention">
      <p className="panel-title">
        <Icon name="check" size={14} /> Suggested tasks from your chats
      </p>
      {done && <p className="muted small">{done}</p>}
      {items.map((p) => (
        <div key={p.id}>
          <button className="link small" onClick={() => onOpenConversation(p.conversation_id)}>
            from “{p.conversation_title || "Untitled chat"}”
          </button>
          <ProposalCard
            proposal={p}
            projects={projects}
            onDone={(message) => {
              setDone(message);
              load();
            }}
            onError={onAuthError}
          />
        </div>
      ))}
    </div>
  );
}
