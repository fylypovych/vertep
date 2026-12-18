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

export const VERTEP_STUDIO_THEME = {
  id: 'vertep',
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
  ],
};

export const STUDIO_SPRITES = [
  { id: 'studio:sprite-01', label: 'Спрайт 1', frame: frame('sprite-01.jpg', 95, 510, 210, 502, 'green') },
  { id: 'studio:sprite-02', label: 'Спрайт 2', frame: frame('sprite-02.jpg', 125, 510, 175, 502, 'green') },
];
