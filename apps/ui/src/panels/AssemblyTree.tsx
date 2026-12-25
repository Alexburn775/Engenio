import { ChevronDown, ChevronRight, Eye, EyeOff, Focus } from "lucide-react";
import { useState, type ReactNode } from "react";
import type { ImportedModel } from "../store/doc";
import { useUi } from "../store/ui";
import { viewport } from "../viewport/control";

class Group {
  title: string;
  members: string[] = [];
  leaves: string[] = [];
  groups = new Map<string, Group>();

  constructor(title: string) {
    this.title = title;
  }

  child(id: string, title: string, name: string) {
    const group = this.groups.get(id) ?? new Group(title);
    group.members.push(name);
    this.groups.set(id, group);
    return group;
  }
}

interface Props {
  names: string[];
  links: Map<string, ImportedModel>;
  searching: boolean;
  children: (name: string) => ReactNode;
}

export function AssemblyTree({ names, links, searching, children }: Props) {
  const hidden = new Set(useUi((s) => s.hidden));
  const setHidden = useUi((s) => s.setHidden);
  const [closed, setClosed] = useState<Set<string>>(new Set());
  const root = new Group("");
  for (const name of names) {
    const model = links.get(name);
    let node = root;
    if (model?.assembly_id) {
      node = node.child(model.assembly_id, model.source, name);
      for (const group of model.step?.groups ?? []) {
        node = node.child(String(group.index), group.name, name);
      }
    }
    node.leaves.push(name);
  }

  function render(node: Group, path: string): ReactNode {
    return <>
      {Array.from(node.groups, ([key, group]) => {
        const id = path + "/" + key;
        const open = searching || !closed.has(id);
        const off = group.members.every((n) => hidden.has(n));
        const show = () => setHidden([...hidden].filter((n) => !group.members.includes(n)));
        const action = off ? "Показать" : "Скрыть";
        return (
          <div className="step-node" key={id}>
            <div className="step-row">
              <button className="step-title" aria-expanded={open} disabled={searching}
                title={group.title} onClick={() => {
                  const next = new Set(closed);
                  if (open) next.add(id);
                  else next.delete(id);
                  setClosed(next);
                }}>
                {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                <span>{group.title}</span>
                <small>{group.members.length}</small>
              </button>
              <button className="part-eye" title="Показать крупно"
                aria-label={`Приблизить ${group.title}`} onClick={() => {
                  show();
                  viewport.fit(group.members);
                }}><Focus size={15} /></button>
              <button className="part-eye" title={action} aria-label={`${action} ${group.title}`}
                onClick={off ? show : () => setHidden([...hidden, ...group.members])}>
                {off ? <EyeOff size={15} /> : <Eye size={15} />}
              </button>
            </div>
            {open && <div className="step-children">{render(group, id)}</div>}
          </div>
        );
      })}
      {node.leaves.map(children)}
    </>;
  }
  return render(root, "");
}
