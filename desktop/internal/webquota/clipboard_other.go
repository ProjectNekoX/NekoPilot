//go:build !windows

package webquota

func getClipboardSeq() uint32 {
	return 0
}

func readClipboardText() (string, bool) {
	return "", false
}
