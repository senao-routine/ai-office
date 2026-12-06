import { DESKS } from "/ui/core/pxroom.js";
import { occupiedIslandProjects } from "/ui/core/labels.js";

// Both renderers reserve a desk before the person gets there. Use the pose from the
// frame just drawn. A pixel actor can also be stationary at an errand destination.
export function occupiedIslands(world, iso, pixel) {
  if (iso) {
    const occupants = world.agents.map(({ id, projectKey, zone }) =>
      ({ projectKey, zone, ...iso.deskOccupancy(id) }));
    return occupiedIslandProjects(occupants, iso.spec.desks.seatsPerPod);
  }
  const actors = new Map(pixel.actors().map((actor) => [actor.id, actor]));
  const occupants = world.agents.map(({ id, projectKey, zone }) => {
    const actor = actors.get(id);
    const seat = actor?.seat;
    const chair = DESKS[seat]?.robot;
    return { projectKey, zone, seat,
      atSeat: actor?.zone === "desk" && chair && actor.x === chair.x && actor.y === chair.y,
      moving: actor?.walking || actor?.entering || actor?.leaving || actor?.kind === "settle" };
  });
  return occupiedIslandProjects(occupants, 1, true);
}
