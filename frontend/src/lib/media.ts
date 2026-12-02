// The media type decides which 3D viewer a logged asset goes to. A molecular
// structure renders in Mol*; a mesh renders in three.js. Projects can
// override the choice when a pipeline labels a file badly.

export type MediaKind = 'molecule' | 'mesh';

const MOLECULE = new Set([
	'chemical/x-pdb',
	'chemical/x-cif',
	'chemical/x-mmcif',
	'chemical/x-ent'
]);

const MESH = new Set([
	'model/gltf-binary',
	'model/gltf+json',
	'model/obj',
	'model/stl',
	'model/ply',
	'application/ply'
]);

function norm(mime: string) {
	return (mime || '').split(';')[0].trim().toLowerCase();
}

export function isMolecule(mime: string): boolean {
	return MOLECULE.has(norm(mime)) || norm(mime).startsWith('chemical/');
}

export function isMesh(mime: string): boolean {
	return MESH.has(norm(mime)) || norm(mime).startsWith('model/');
}

/** `auto` lets the media type decide; otherwise the user's choice wins. */
export function mediaKind(mime: string, override = 'auto'): MediaKind {
	if (override === 'molecule' || override === 'mesh') return override;
	return isMesh(mime) ? 'mesh' : 'molecule';
}

export function moleculeFormat(mime: string): 'pdb' | 'mmcif' {
	return /cif/i.test(mime) ? 'mmcif' : 'pdb';
}

export function meshFormat(mime: string): 'gltf' | 'obj' | 'stl' | 'ply' {
	const m = norm(mime);
	if (m.includes('gltf')) return 'gltf';
	if (m.includes('obj')) return 'obj';
	if (m.includes('stl')) return 'stl';
	if (m.includes('ply')) return 'ply';
	return 'gltf';
}