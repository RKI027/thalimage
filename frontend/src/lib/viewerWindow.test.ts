import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ImageSummary, Neighbors } from './types';

const getNeighbors = vi.fn();
vi.mock('./api', () => ({ getNeighbors: (...args: unknown[]) => getNeighbors(...args) }));

const { ViewerWindow } = await import('./viewerWindow.svelte');

const summary = (hash: string) => ({ content_hash: hash }) as ImageSummary;
const hashes = (items: ImageSummary[]) => items.map((i) => i.content_hash);

function window(
	before: string[],
	position: number,
	after: string[],
	total: number
): Neighbors {
	return { before: before.map(summary), after: after.map(summary), position, total_count: total };
}

/** A window the size of `window` around `hash`, in the middle of `total`. */
function around(hash: string, before: string[], after: string[], position: number, total: number) {
	getNeighbors.mockResolvedValueOnce(window(before, position, after, total));
	return summary(hash);
}

function deferred<T>() {
	let resolve!: (v: T) => void;
	const promise = new Promise<T>((r) => (resolve = r));
	return { promise, resolve };
}

const flush = () => new Promise((r) => setTimeout(r, 0));

// Small sizes so a window sits in a handful of images; the page uses the
// defaults.
const options = { window: 4, edge: 1 };
const viewer = () => new ViewerWindow(async () => ({ sort: 'name' }), options);

describe('ViewerWindow', () => {
	beforeEach(() => {
		getNeighbors.mockReset();
	});

	it('fetches the window around an image and places it in the listing', async () => {
		const w = viewer();
		expect(await w.refresh(around('c', ['a', 'b'], ['d'], 2, 10), 'c')).toBe(true);
		expect(hashes(w.neighbors)).toEqual(['a', 'b', 'c', 'd']);
		expect(w.currentIndex).toBe(2);
		expect(w.position).toBe(2);
		expect(w.total).toBe(10);
		expect(getNeighbors).toHaveBeenCalledWith('c', { sort: 'name', window: 4 });
	});

	it('carries the image’s own near-duplicate group into its entry', async () => {
		const w = viewer();
		getNeighbors.mockResolvedValueOnce({ ...window([], 0, [], 5), duplicate_group: 7 });
		await w.refresh(summary('b'), 'b');
		expect(w.neighbors[0].duplicate_group).toBe(7);
	});

	it('is empty and stays that way without a listing to walk', async () => {
		const w = new ViewerWindow(async () => null, options);
		expect(await w.refresh(summary('a'), 'a')).toBe(false);
		expect(w.neighbors).toEqual([]);
		expect(w.currentIndex).toBe(-1);
		expect(getNeighbors).not.toHaveBeenCalled();
	});

	it('refetches as navigation nears an end of the window, not before', async () => {
		const w = viewer();
		await w.refresh(around('c', ['a', 'b'], ['d', 'e'], 2, 100), 'c');

		getNeighbors.mockResolvedValueOnce(window(['c', 'd'], 4, ['f', 'g'], 100));
		expect(w.step(1)?.content_hash).toBe('d');
		await flush();
		expect(getNeighbors).toHaveBeenCalledTimes(1);

		expect(w.step(1)?.content_hash).toBe('e');
		await flush();
		expect(getNeighbors).toHaveBeenCalledTimes(2);
		expect(getNeighbors.mock.calls[1]).toEqual(['e', { sort: 'name', window: 4 }]);
		expect(hashes(w.neighbors)).toEqual(['c', 'd', 'e', 'f', 'g']);
		expect(w.position).toBe(4);
	});

	it('does not refetch at the listing’s own ends', async () => {
		const atStart = viewer();
		await atStart.refresh(around('a', [], ['b', 'c'], 0, 100), 'a');
		expect(atStart.covers(0)).toBe(true);

		const atEnd = viewer();
		await atEnd.refresh(around('z', ['x', 'y'], [], 99, 100), 'z');
		expect(atEnd.covers(2)).toBe(true);
	});

	it('walks only the window it holds, and stops at its ends', async () => {
		const w = viewer();
		// The window is the whole listing, so neither end asks for a refetch.
		await w.refresh(around('c', ['a', 'b'], ['d', 'e'], 2, 5), 'c');
		expect(w.step(-1)?.content_hash).toBe('b');
		expect(w.step(-1)?.content_hash).toBe('a');
		expect(w.step(-1)).toBeNull();
		expect(w.position).toBe(0);

		w.currentIndex = 2;
		expect(w.step(2)?.content_hash).toBe('e');
		expect(w.step(1)).toBeNull();
	});

	it('keeps a prefetch failure from the caller’s way', async () => {
		const w = viewer();
		await w.refresh(around('c', ['a', 'b'], ['d', 'e'], 2, 100), 'c');
		getNeighbors.mockRejectedValueOnce(new Error('offline'));
		w.step(1);
		w.step(1);
		await flush();
		expect(w.currentIndex).toBe(4);
	});

	it('drops a response that no longer holds the image shown', async () => {
		const w = viewer();
		await w.refresh(around('c', ['a', 'b'], ['d'], 2, 10), 'c');
		expect(await w.refresh(around('x', ['a', 'b'], ['d'], 2, 10), 'z')).toBe(false);
		expect(hashes(w.neighbors)).toEqual(['a', 'b', 'c', 'd']);
	});

	it('runs one refresh at a time unless forced', async () => {
		const w = viewer();
		await w.refresh(around('c', ['a', 'b'], ['d'], 2, 10), 'c');

		const slow = deferred<Neighbors>();
		getNeighbors.mockReturnValueOnce(slow.promise);
		const first = w.refresh(summary('d'), 'c');
		await flush();
		expect(getNeighbors).toHaveBeenCalledTimes(2);

		getNeighbors.mockResolvedValueOnce(window(['c'], 3, ['e'], 10));
		expect(await w.refresh(summary('d'), 'c')).toBe(false);
		expect(getNeighbors).toHaveBeenCalledTimes(2);

		const forced = w.refresh(summary('d'), 'd', true);
		await flush();
		expect(getNeighbors).toHaveBeenCalledTimes(3);
		slow.resolve(window(['a', 'b', 'c'], 3, ['e'], 10));
		await Promise.all([first, forced]);
		expect(hashes(w.neighbors)).toEqual(['a', 'b', 'c', 'd', 'e']);
	});

	it('points at an image it already holds, and refuses one it does not', async () => {
		const w = viewer();
		await w.refresh(around('c', ['a', 'b'], ['d'], 2, 10), 'c');
		expect(w.show('b')).toBe(true);
		expect(w.currentIndex).toBe(1);
		expect(w.show('z')).toBe(false);
		expect(w.currentIndex).toBe(1);
	});

	it('forgets the listing when the browsing context goes away', async () => {
		const w = viewer();
		await w.refresh(around('c', ['a', 'b'], ['d'], 2, 10), 'c');
		w.clear();
		expect(w.neighbors).toEqual([]);
		expect(w.total).toBe(0);
		expect(w.position).toBe(-1);
	});
});
