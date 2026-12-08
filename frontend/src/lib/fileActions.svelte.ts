/**
 * The viewer's delete and rename confirmations. Each is pinned to the image it
 * was asked for, so navigating while the dialog or its request is open cannot
 * change the files the action reaches, and a retry still names the same files.
 */
import { deleteImage, getImageCopies, renameImage } from './api';
import { deletionFailures, readOnlySources } from './imageCopies';
import type { ImageCopy } from './types';

/** The image a dialog is confirming, its copies, and why it is still open. */
export interface Confirmation {
	hash: string;
	copies: ImageCopy[];
	message: string;
}

export class FileActions {
	deleting = $state<Confirmation | null>(null);
	renaming = $state<Confirmation | null>(null);

	/** Folders of sources holding a copy the rename may not change. */
	get renamingReadOnly(): string[] {
		return this.renaming ? readOnlySources(this.renaming.copies) : [];
	}

	/** Whether a confirmation is open, so shortcuts leave the page alone. */
	get busy(): boolean {
		return this.deleting !== null || this.renaming !== null;
	}

	async askDelete(hash: string): Promise<void> {
		this.deleting = await this.#confirming(hash);
	}

	async askRename(hash: string): Promise<void> {
		this.renaming = await this.#confirming(hash);
	}

	cancelDelete(): void {
		this.deleting = null;
	}

	cancelRename(): void {
		this.renaming = null;
	}

	/** Delete the files of the image the dialog asked about. Resolves to its
	 * hash once they are all gone, or to null while the dialog stays open
	 * with what could not be deleted. */
	async confirmDelete(): Promise<string | null> {
		const pinned = this.deleting;
		if (!pinned) return null;
		const { hash } = pinned;
		try {
			const result = await deleteImage(hash);
			const message = deletionFailures(result);
			if (!message) {
				this.deleting = null;
				return hash;
			}
			this.deleting = { hash, copies: await getImageCopies(hash), message };
		} catch (e) {
			this.deleting = {
				hash,
				copies: pinned.copies,
				message: e instanceof Error ? e.message : 'Delete failed'
			};
		}
		return null;
	}

	/** Rename the files of the image the dialog asked about to its hash.
	 * Resolves to its hash once every file and sidecar is in place, or to
	 * null while the dialog stays open with what was left behind. */
	async confirmRename(): Promise<string | null> {
		const pinned = this.renaming;
		if (!pinned) return null;
		const { hash } = pinned;
		try {
			const result = await renameImage(hash);
			const problems = [
				...result.failed.map((f) => `${f.relative_path} could not be renamed (${f.error})`),
				...result.kept_sidecars.map(
					(p) => `${p} was left in place: its new name holds a different file`
				)
			];
			if (problems.length === 0) {
				this.renaming = null;
				return hash;
			}
			this.renaming = { hash, copies: await getImageCopies(hash), message: problems.join('; ') };
		} catch (e) {
			this.renaming = {
				hash,
				copies: pinned.copies,
				message: e instanceof Error ? e.message : 'Rename failed'
			};
		}
		return null;
	}

	async #confirming(hash: string): Promise<Confirmation> {
		try {
			return { hash, copies: await getImageCopies(hash), message: '' };
		} catch (e) {
			return {
				hash,
				copies: [],
				message: e instanceof Error ? e.message : 'Could not list the files'
			};
		}
	}
}
