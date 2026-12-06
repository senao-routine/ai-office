import { projectKey } from "../core/world.js";
import { listGroups } from "../core/listgroups.js";
export { roomLabels, overlayBox } from "../core/labels.js";

// The relay omits cwd. In session mode its roster ID identifies an avatar,
// so use the available project name for both the seating plan and the list.
function mobileKey(entry, office) {
  const name = entry.name || entry.dept;
  if (!entry.projectKey && !entry.cwd && !entry.external && name
      && (office.avatarMode === "session" || !entry.projectId)) {
    return "name:" + name.normalize("NFC");
  }
  return projectKey(entry);
}

export function roomOffice(office) {
  const field = office.roster?.length ? "roster" : "employees";
  return { ...office, [field]: (office[field] || []).map((entry) =>
    ({ ...entry, projectKey: mobileKey(entry, office) })) };
}

export function projectCatalog(office, collapsed, needsTurn, query = "") {
  const owners = new Map();
  for (const project of office.roster || []) {
    owners.set(project.session, project);
    for (const member of project.sessions || []) owners.set(member.session, project);
  }
  const members = new Map();
  for (const e of [...(office.employees || []), ...(office.roster || [])]) {
    if (!e?.session || members.has(e.session)) continue;
    const owner = owners.get(e.session) || e;
    const lead = owner.session === e.session;
    members.set(e.session, { ...e, entry: e, name: e.title || e.disp || e.session,
      projectKey: mobileKey(owner, office), projectName: owner.name || owner.dept || e.dept || owner.disp || "",
      attention: needsTurn(e) || (lead && needsTurn(owner)) });
  }
  const { turn, groups } = listGroups([...members.values()], collapsed, query);
  return { turn, groups, members, numbers: new Map(turn.map((row, i) => [row.session, i + 1])) };
}
