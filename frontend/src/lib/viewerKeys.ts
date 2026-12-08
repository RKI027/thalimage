/** What a key press asks the viewer to do. */
export type ViewerIntent =
	| 'prev'
	| 'next'
	| 'back'
	| 'exit-slideshow'
	| 'toggle-info'
	| 'toggle-play'
	| 'start-slideshow'
	| 'toggle-fullscreen'
	| 'toggle-shuffle'
	| 'toggle-weighted'
	| 'toggle-video'
	| 'review-group';

export interface ViewerKeyState {
	inSlideshow: boolean;
	isVideo: boolean;
	/** A delete or rename confirmation is open. */
	busy: boolean;
	/** The image shown has a near-duplicate group to review. */
	reviewable: boolean;
}

/** The action `key` stands for in the viewer, or null when it has none. */
export function viewerIntent(key: string, state: ViewerKeyState): ViewerIntent | null {
	if (state.busy) return null;
	switch (key) {
		case 'ArrowLeft':
			return 'prev';
		case 'ArrowRight':
			return 'next';
		case 'Escape':
			return state.inSlideshow ? 'exit-slideshow' : 'back';
		case 'i':
			return 'toggle-info';
		case ' ':
			return state.inSlideshow ? 'toggle-play' : 'start-slideshow';
		case 'f':
			return state.inSlideshow ? 'toggle-fullscreen' : null;
		case 's':
			return state.inSlideshow ? 'toggle-shuffle' : null;
		case 'e':
			return state.inSlideshow ? 'toggle-weighted' : null;
		case 'k':
			return state.isVideo ? 'toggle-video' : null;
		case 'r':
			return !state.inSlideshow && state.reviewable ? 'review-group' : null;
		default:
			return null;
	}
}
