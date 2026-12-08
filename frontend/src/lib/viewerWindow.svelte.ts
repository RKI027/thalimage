/**
 * The viewer's neighbour window: the listing around the image shown, and
 * refetching it as navigation comes near either end, so prev/next always has
 * an image to step to.
 */
import { getNeighbors, type ListingParams } from './api';
import type { ImageSummary } from './types';

// Neighbours fetched on each side of the current image.
const WINDOW = 500;
// A new window is fetched once navigation comes within this many images of
// either end (unless that end is the listing's own).
const WINDOW_EDGE = 50;

export interface ViewerWindowOptions {
	/** Images to keep either side of the one shown. */
	window?: number;
	/** How close to either end navigation may come before the window refetches. */
	edge?: number;
}

export class ViewerWindow {
	neighbors = $state<ImageSummary[]>([]);
	currentIndex = $state(-1);
	/** Listing position of `neighbors[0]`, and the listing's size. */
	windowStart = $state(0);
	total = $state(0);

	#listing: () => Promise<ListingParams | null>;
	#window: number;
	#edge: number;
	#inFlight = false;

	/** `listing` is the listing to walk, or null when there is none. */
	constructor(listing: () => Promise<ListingParams | null>, options: ViewerWindowOptions = {}) {
		this.#listing = listing;
		this.#window = options.window ?? WINDOW;
		this.#edge = options.edge ?? WINDOW_EDGE;
	}

	/** The image's place in the listing; -1 when the window does not hold it. */
	get position(): number {
		return this.currentIndex >= 0 ? this.windowStart + this.currentIndex : -1;
	}

	/** Whether the window reaches far enough past `index` on both sides (or to
	 * the listing's own ends) that no refetch is needed yet. */
	covers(index: number): boolean {
		const atListingStart = this.windowStart === 0;
		const atListingEnd = this.windowStart + this.neighbors.length >= this.total;
		return (
			(index >= this.#edge || atListingStart) &&
			(this.neighbors.length - 1 - index >= this.#edge || atListingEnd)
		);
	}

	/** Point the window at `hash`; false when it does not hold that image. */
	show(hash: string): boolean {
		const index = this.neighbors.findIndex((n) => n.content_hash === hash);
		if (index < 0) return false;
		this.currentIndex = index;
		return true;
	}

	/** Fetch the window around `around`, whose own entry takes the listing's
	 * duplicate group. The page may have navigated past `around` while the
	 * request ran: `shownHash` is the image it shows by then, and a window
	 * that no longer holds it is dropped. Runs one at a time unless forced
	 * (the image shown lies outside the current window). */
	async refresh(around: ImageSummary, shownHash: string, force = false): Promise<boolean> {
		const listing = await this.#listing();
		if (!listing) {
			this.clear();
			return false;
		}
		if (this.#inFlight && !force) return false;
		this.#inFlight = true;
		try {
			const nb = await getNeighbors(around.content_hash, { ...listing, window: this.#window });
			const fetched = [
				...nb.before,
				{ ...around, duplicate_group: nb.duplicate_group },
				...nb.after
			];
			const index = fetched.findIndex((n) => n.content_hash === shownHash);
			if (index < 0) return false;
			this.neighbors = fetched;
			this.windowStart = nb.position - nb.before.length;
			this.total = nb.total_count;
			this.currentIndex = index;
			return true;
		} finally {
			this.#inFlight = false;
		}
	}

	/** Move `delta` images through the window, refetching ahead of a move that
	 * nears an end. Returns the image to navigate to, or null at the window's
	 * ends. */
	step(delta: number): ImageSummary | null {
		// Move now rather than when the image arrives, so a second press
		// during a slow load steps on from here instead of repeating.
		const index = this.currentIndex + delta;
		if (index < 0 || index >= this.neighbors.length) return null;
		this.currentIndex = index;
		const target = this.neighbors[index];
		if (!this.covers(index)) {
			// A prefetch that fails is retried by the load of the image it was for.
			void this.refresh(target, target.content_hash).catch(() => {});
		}
		return target;
	}

	/** Forget the listing, as when the browsing context goes away. */
	clear(): void {
		this.neighbors = [];
		this.currentIndex = -1;
		this.windowStart = 0;
		this.total = 0;
	}
}
