// Theme changes must not mutate job or character state. Coordinates are
// percentages in the source image, anchored at each sprite's feet.
export interface StudioFrame {
  sheet: string; x: number; y: number; width: number; height: number; key: 'green' | 'light';
}
const asset = '/assets/virtual-studio/';
const frame = (sheet: string, x: number, y: number, width: number, height: number, key: StudioFrame['key']): StudioFrame =>
  ({ sheet: asset + sheet, x, y, width, height, key });
const standingCrops = [[70, 220], [374, 201], [634, 241], [915, 275], [1230, 240]] as const;
const crew = (column: 0 | 1 | 2 | 3 | 4) => {
  const [x, width] = standingCrops[column];
  return frame('crew.jpeg', x, 0, width, 540, 'light');
};

const actionCrops = [[0, 296], [296, 279], [575, 280], [855, 324], [1179, 357]] as const;
const actionFrame = (column: number, alternate = false) => {
  const [x, width] = actionCrops[column];
  return frame('crew-tools.jpeg', x, alternate ? 515 : 15, width, 482, 'light');
};

type StudioPoint = { x: number; y: number };
interface StudioWorkplace extends StudioPoint {
  id: string;
  name: string;
  stages: readonly string[];
  frame: StudioFrame;
  working: readonly [StudioFrame, StudioFrame];
  entry: StudioPoint;
  approach: StudioPoint;
  scale?: number;
  depth?: number;
}
interface StudioTheme {
  id: string;
  name: string;
  background: string;
  actorArea: StudioPoint & { width: number };
  roles: readonly StudioWorkplace[];
}

const VERTEP_STUDIO_THEME: StudioTheme = {
  id: 'vertep',
  name: 'Вертеп',
  background: asset + 'vertep.jpeg',
  actorArea: { x: 30, y: 82, width: 35 },
  roles: [
    { id: 'writer', name: 'Сценарист', stages: ['script'], x: 41, y: 42, frame: crew(0) },
    { id: 'editor', name: 'Редакторка', stages: ['edit'], x: 46, y: 42, frame: crew(1) },
    { id: 'artist', name: 'Художниця', stages: ['storyboard', 'draw'], x: 55, y: 42, frame: crew(2) },
    { id: 'sound', name: 'Звукорежисер', stages: ['tts', 'audio'], x: 67, y: 71, frame: crew(3) },
    { id: 'assembly', name: 'Монтажерка', stages: ['assembly'], x: 87, y: 72, frame: crew(4) },
    { id: 'photo', name: 'Фотограф', stages: ['image', 'photo'], x: 24, y: 75,
      frame: frame('photo.jpeg', 795, 0, 510, 1024, 'light') },
    { id: 'camera', name: 'Камерамен', stages: ['video'], x: 76, y: 83,
      frame: frame('camera.jpeg', 846, 0, 424, 1024, 'light') },
  ].map((role, index) => ({
    ...role,
    working: (index < 5
      ? [actionFrame(index), actionFrame(index, true)]
      : [role.frame, index === 5
        ? frame('photo.jpeg', 180, 0, 515, 1024, 'light')
        : frame('camera.jpeg', 149, 0, 500, 1024, 'light')]) as [StudioFrame, StudioFrame],
    // These are positions on the occupied floor, not diagonal shortcuts
    // through walls or furniture. The final point is anchored at the feet.
    entry: { x: role.y < 60 ? 32 : 46, y: role.y },
    approach: { x: role.x, y: role.y },
    depth: role.y < 60 ? 1 : 2,
  })),
};

const WORKSHOP_POSITIONS: Record<string, StudioPoint> = {
  writer: { x: 13, y: 53 }, editor: { x: 25, y: 53 }, artist: { x: 37, y: 53 },
  sound: { x: 63, y: 53 }, assembly: { x: 79, y: 53 }, photo: { x: 65, y: 82 },
  camera: { x: 85, y: 82 },
};
const WORKSHOP_STUDIO_THEME: StudioTheme = {
  id: 'workshop',
  name: 'Майстерня',
  background: asset + 'workshop.svg',
  actorArea: { x: 12, y: 86, width: 42 },
  roles: VERTEP_STUDIO_THEME.roles.map(role => {
    const site = WORKSHOP_POSITIONS[role.id];
    return { ...role, ...site,
      entry: { x: 50, y: 71 },
      approach: { x: site.x, y: 71 },
      scale: 0.9,
      depth: site.y > 60 ? 2 : 1,
    };
  }),
};

export const STUDIO_THEMES: readonly StudioTheme[] = [VERTEP_STUDIO_THEME, WORKSHOP_STUDIO_THEME];

export const STUDIO_SPRITES = [
  { id: 'studio:sprite-01', label: 'Спрайт 1', frame: frame('sprite-01.jpg', 95, 510, 210, 502, 'green') },
  { id: 'studio:sprite-02', label: 'Спрайт 2', frame: frame('sprite-02.jpg', 125, 510, 175, 502, 'green') },
];
