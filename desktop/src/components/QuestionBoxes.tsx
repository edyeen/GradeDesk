import type { QuestionItem } from '../types';
import type { Field, Focus } from '../questionBoxEdit';

interface Props {
  item: QuestionItem;
  focus: Focus;
  interactive: boolean;
  batch: boolean;
}

const fields: Field[] = ['write_box', 'number_bbox'];

export function QuestionBoxes({item, focus, interactive, batch}: Props) {
  return <g data-question={item.id} className={batch || interactive
    ? (focus ? 'pointer-events-auto cursor-move' : 'pointer-events-auto cursor-pointer') : ''}>
    {fields.map(field => {
      const box = item[field];
      if (!box) return null;
      const active = focus === 'both' || focus === field;
      const color = field === 'write_box' ? '#0D9488' : '#D97706';
      return <rect key={field} data-field={field}
        x={box[0]*1000} y={box[1]*1000} width={(box[2]-box[0])*1000} height={(box[3]-box[1])*1000}
        fill={color} fillOpacity={active ? .2 : .05}
        stroke={color} strokeOpacity={active ? 1 : .65} strokeWidth={active ? 3.5 : 1.5}
        vectorEffect="non-scaling-stroke" />;
    })}
    {item.omr_boxes?.map((b,i) => b?.length === 4 && <rect key={i}
      x={b[0]*1000} y={b[1]*1000} width={(b[2]-b[0])*1000} height={(b[3]-b[1])*1000}
      fill="none" stroke="#2563EB" strokeWidth={focus && focus !== 'number_bbox' ? 1.8 : 1}
      pointerEvents="none" vectorEffect="non-scaling-stroke" />)}
  </g>;
}

export function BoxHandles({item, focus}: Pick<Props,'item'|'focus'>) {
  return fields.map(field => {
    const b = item[field];
    if (!b || (focus !== 'both' && focus !== field)) return null;
    return <span key={field} data-question={item.id} data-field={field} data-resize="true"
      title={field === 'write_box' ? '拖动缩放书写框' : '拖动缩放题号框'}
      className="absolute z-30 h-3 w-3 cursor-nwse-resize rounded-[2px] border border-white shadow"
      style={{left: b[2]*100+'%', top: b[3]*100+'%', transform:'translate(-65%, -65%)',
        background: field === 'write_box' ? '#0D9488' : '#D97706'}} />;
  });
}
