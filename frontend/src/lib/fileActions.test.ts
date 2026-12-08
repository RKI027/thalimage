import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ImageCopy } from './types';

const getImageCopies = vi.fn();
const deleteImage = vi.fn();
const renameImage = vi.fn();
vi.mock('./api', () => ({
	getImageCopies: (...a: unknown[]) => getImageCopies(...a),
	deleteImage: (...a: unknown[]) => deleteImage(...a),
	renameImage: (...a: unknown[]) => renameImage(...a)
}));

const { FileActions } = await import('./fileActions.svelte');

const copy = (relative_path: string, writable = true) =>
	({ source_id: 1, source_path: '/images', relative_path, writable, sidecars: [] }) as ImageCopy;

const failures = { failed: [{ source_id: 1, relative_path: 'a.png', error: 'permission denied' }] };

describe('FileActions', () => {
	beforeEach(() => {
		getImageCopies.mockReset();
		getImageCopies.mockResolvedValue([]);
		deleteImage.mockReset();
		renameImage.mockReset();
	});

	it('asks with the image’s copies, ready to confirm', async () => {
		const actions = new FileActions();
		getImageCopies.mockResolvedValueOnce([copy('/ro/a.png', false)]);
		await actions.askDelete('a');

		expect(actions.deleting).toEqual({ hash: 'a', copies: [copy('/ro/a.png', false)], message: '' });
		expect(getImageCopies).toHaveBeenCalledWith('a');
		expect(actions.renaming).toBeNull();
	});

	it('asks without copies when they cannot be listed, saying so', async () => {
		const actions = new FileActions();
		getImageCopies.mockRejectedValueOnce(new Error('network down'));
		await actions.askDelete('a');
		expect(actions.deleting).toEqual({ hash: 'a', copies: [], message: 'network down' });
	});

	it('deletes the files of the image it asked about, and reports which', async () => {
		const actions = new FileActions();
		await actions.askDelete('a');
		deleteImage.mockResolvedValueOnce({ deleted: 2, sidecars: 0, failed: [] });
		expect(await actions.confirmDelete()).toBe('a');
		expect(deleteImage).toHaveBeenCalledWith('a');
		expect(actions.deleting).toBeNull();
	});

	it('keeps the dialog pinned and open when some files could not be deleted', async () => {
		const actions = new FileActions();
		await actions.askDelete('a');
		deleteImage.mockResolvedValueOnce({ deleted: 1, sidecars: 0, ...failures });
		getImageCopies.mockResolvedValueOnce([copy('a.png')]);
		expect(await actions.confirmDelete()).toBeNull();
		expect(actions.deleting?.hash).toBe('a');
		expect(actions.deleting?.message).toContain('a.png (permission denied)');

		deleteImage.mockResolvedValueOnce({ deleted: 1, sidecars: 0, failed: [] });
		expect(await actions.confirmDelete()).toBe('a');
		expect(deleteImage).toHaveBeenLastCalledWith('a');
	});

	it('keeps the dialog open with the error when the request fails', async () => {
		const actions = new FileActions();
		getImageCopies.mockResolvedValueOnce([copy('a.png')]);
		await actions.askDelete('a');
		deleteImage.mockRejectedValueOnce(new Error('source is read-only'));
		expect(await actions.confirmDelete()).toBeNull();
		expect(actions.deleting).toEqual({
			hash: 'a',
			copies: [copy('a.png')],
			message: 'source is read-only'
		});
	});

	it('leaves the deletion pinned when a rename is asked for meanwhile', async () => {
		const actions = new FileActions();
		getImageCopies.mockResolvedValue([]);
		await actions.askDelete('a');
		await actions.askRename('b');
		deleteImage.mockResolvedValueOnce({ deleted: 1, sidecars: 0, failed: [] });
		expect(await actions.confirmDelete()).toBe('a');
		expect(actions.renaming?.hash).toBe('b');
	});

	it('renames every copy to the hash, naming what was left behind', async () => {
		const actions = new FileActions();
		getImageCopies.mockResolvedValueOnce([copy('a.png')]);
		await actions.askRename('a');
		renameImage.mockResolvedValueOnce({
			renamed: 1,
			deleted: 0,
			kept_sidecars: ['a.png.json'],
			failed: []
		});
		getImageCopies.mockResolvedValueOnce([copy('a.png')]);
		expect(await actions.confirmRename()).toBeNull();
		expect(actions.renaming?.message).toContain('a.png.json was left in place');
		expect(renameImage).toHaveBeenCalledWith('a');

		renameImage.mockResolvedValueOnce({ renamed: 1, deleted: 0, kept_sidecars: [], failed: [] });
		expect(await actions.confirmRename()).toBe('a');
		expect(actions.renaming).toBeNull();
	});

	it('blocks the rename when a copy lies in a source it may not change', async () => {
		const actions = new FileActions();
		getImageCopies.mockResolvedValueOnce([copy('/rw/a.png'), copy('/ro/a.png', false)]);
		await actions.askRename('a');
		expect(actions.renamingReadOnly).toEqual(['/images']);
		expect(actions.busy).toBe(true);
	});

	it('forgets a confirmation that was cancelled', async () => {
		const actions = new FileActions();
		await actions.askDelete('a');
		await actions.askRename('a');
		actions.cancelDelete();
		expect(actions.deleting).toBeNull();
		expect(actions.renaming?.hash).toBe('a');
		actions.cancelRename();
		expect(actions.renaming).toBeNull();
		expect(actions.busy).toBe(false);
	});
});
