import QtQuick 2.15

// Standalone number row: Esc 1 2 3 4 5 6 7 8 9 0 - =
//
// Thirteen 1u keys, which is exactly the compact grid's 13.0 units, so the
// row sits flush above a compact keyboard with no side gutters.
//
// It exists for the compact view, where the digits live behind the ?123 hop.
// There is no toggle: Main.qml's `showNumberRow` derives visibility from
// whether the active layout already carries a `number` row of its own, so
// this panel fills in for exactly the layouts that lack one (the compact
// variants) and never stacks a second, narrower number row on a full-size
// layout that has one built in.
//
// The leading slot is Esc, not the physical keyboard's ` / ~ . Compact traded
// Esc onto the ?123 layer to make room for Del (docs/architecture/
// COMPACT_VIEW.md), which put the single most common "get me out of this
// dialog" key behind a hop; this row puts it back at the top-left corner
// where it lives on a real keyboard. Backtick is not lost - it stays on ?123
// row 2, and the full-size layouts keep their own ` in the layout JSON.
// Esc duplicates the ?123 one on purpose: ?123 stays the fallback for any
// future layout that shows the compact grid without this row.
//
// Char behaviour deliberately mirrors the main grid's char keys key-for-key:
// shift shows and types the shifted glyph, right-click types it without
// touching the sticky shift state, and both paths flash the preview bubble.
// Esc takes none of that (a preview bubble over Esc isn't "what it typed",
// and a special key has no shifted variant). The three callbacks are passed
// in as function properties because a component in this directory cannot see
// Main.qml's `root` id.
Item {
    id: numRow

    // Scan-target identity, set by Main.qml. The id format lives once, on
    // Main.qml's root, so that six surfaces cannot drift into handing a
    // scanner colliding ids. Empty section means this panel is not exposed.
    property string scanSection: ""
    property var scanIdFor: null
    function _scanId(row, idx) {
        return (scanIdFor && scanSection !== "") ? scanIdFor(scanSection, row, idx) : ""
    }

    property real keyW: 48
    property real keyH: 36
    property real keySpacing: 2
    // Each key's share of the gap around it; see KeyButton's
    // `hitMarginH`.  0 by default so the component is unchanged for a
    // caller that does not set them.
    property real hitMarginH: 0
    property real hitMarginV: 0
    property color keyColor: "#333333"
    property color keyPressedColor: "#5a5a5a"
    property color keyTextColor: "#e0e0e0"
    property color accentColor: "#4a9eff"
    // Fill for the panel's Esc, matching the compact grid's other editing
    // keys (see Main.qml's `accentKeyColor` for why this is a blend rather
    // than the raw accent). Defaults to the ordinary key colour so the
    // component still looks right if a caller does not set it.
    property color accentKeyColor: keyColor
    property color borderColor: "#505050"
    // Key Colours table from Main.qml; null (the default) leaves every
    // key on the colours above.  See KeyButton.role.
    property var roleColors: null

    property bool shiftOn: false
    property bool rightClickShift: true
    property bool keyPreviewEnabled: true
    // Hold a digit to repeat it. Mirrors the main grid's letters; see
    // `characterRepeat` in Main.qml for why it is a setting. Defaults to
    // true to match Main.qml/UnifiedSettingsPanel/KeyButton's own default:
    // a caller that forgets to pass this through must still land on the
    // shipped behaviour, not silently revert to the pre-1.2.1 one.
    property bool characterRepeat: true
    property int repeatDelay: 500
    property int repeatInterval: 120
    // Game latch mode (issue #43): held keys render with active + lockBar.
    property var latchedKeys: []
    property bool latchModeActive: false
    function isKeyLatched(keyName) {
        if (!keyName || !numRow.latchedKeys || numRow.latchedKeys.length === 0)
            return false
        return numRow.latchedKeys.indexOf(String(keyName).toLowerCase()) !== -1
    }

    // Wired to root.showKeyPreview / hideKeyPreview in Main.qml.
    property var previewFn: null
    property var hidePreviewFn: null

    readonly property var keyDefs: [
        { special: "escape", display: "Esc" },
        { key: "1", shifted: "!" },
        { key: "2", shifted: "@" },
        { key: "3", shifted: "#" },
        { key: "4", shifted: "$" },
        { key: "5", shifted: "%" },
        { key: "6", shifted: "^" },
        { key: "7", shifted: "&" },
        { key: "8", shifted: "*" },
        { key: "9", shifted: "(" },
        { key: "0", shifted: ")" },
        { key: "-", shifted: "_" },
        { key: "=", shifted: "+" }
    ]

    implicitWidth: numLayout.implicitWidth
    implicitHeight: numLayout.implicitHeight

    // A plain Row, NOT a RowLayout, and that is load-bearing. This is the
    // canonical copy of the rationale; the other panels point here.
    //
    // QtQuick.Layouts rounds every child up to a whole pixel, so 13 keys of
    // 69.23 px each became 13 of 70 and the row rendered 10 px wider than the
    // keyboard grid it is supposed to sit flush with, overhanging the window
    // and clipping its last key. The main keyboard rows are plain Rows for
    // the same reason: keyW is a float derived from the window width, and
    // every panel that has to line up with the keys underneath it must
    // consume that float identically. Applies to NavigationPanel (Grid) and
    // NumpadPanel (Column of Rows) as well, which reserve their own unit
    // budget in Main.qml's minimumWidth.
    Row {
        id: numLayout
        spacing: numRow.keySpacing

        Repeater {
            model: numRow.keyDefs

            KeyButton {
                id: numKey
                property var kd: modelData

                keyText: kd.special ? kd.display : kd.key
                displayText: kd.special ? kd.display
                                        : (numRow.shiftOn ? kd.shifted : kd.key)
                keyWidth: numRow.keyW
                keyHeight: numRow.keyH
                hitMarginH: numRow.hitMarginH
                hitMarginV: numRow.hitMarginV
                targetId: numRow._scanId(0, index)
                fontSize: kd.special ? 11 : 14
                isSpecial: !!kd.special
                isActive: numRow.isKeyLatched(kd.special ? kd.special : kd.key)
                isLocked: numRow.isKeyLatched(kd.special ? kd.special : kd.key)
                // This panel's keyDefs are its own shape rather than the
                // layout JSON's, so the role is read here instead of
                // through Main.qml's keyRoleFor.  Esc is an editing key;
                // "-" and "=" are punctuation, not digits.
                role: kd.special ? "edit"
                                 : (kd.key >= "0" && kd.key <= "9" ? "digit" : "punct")
                roleColors: numRow.roleColors
                // Digits follow the same setting the letters do, so
                // holding "0" behaves like holding "o". Esc opts out
                // whatever the setting says: a repeating Esc on a slow
                // release would close a dialog and then whatever is
                // behind it.
                enableRepeat: !numRow.latchModeActive && (kd.special ? false : numRow.characterRepeat)
                repeatDelay: numRow.repeatDelay
                repeatInterval: numRow.repeatInterval
                // Same 800 ms hard floor as the main grid's letters (see
                // KeyButton's `repeatArmFloorMs`); Esc is not a repeat
                // target at all so it stays at the no-floor default.
                repeatArmFloorMs: kd.special ? 0 : 800
                // Esc is the only special key here, and it is one of the
                // editing keys the compact grid accents.
                keyColor: kd.special ? numRow.accentKeyColor : numRow.keyColor
                keyPressedColor: numRow.keyPressedColor
                keyTextColor: numRow.keyTextColor
                accentColor: numRow.accentColor
                borderColor: numRow.borderColor

                onKeyPressed: {
                    if (kd.special) {
                        // No preview bubble: a bubble over Esc isn't "what it
                        // typed", matching the main grid's special keys.
                        keyboard.pressSpecialKey(kd.special)
                        return
                    }
                    var ch = (!numRow.latchModeActive && numRow.shiftOn) ? kd.shifted : kd.key
                    keyboard.pressKey(ch)
                    if (numRow.keyPreviewEnabled && numRow.previewFn)
                        numRow.previewFn(numKey, ch)
                }

                // pressKeyLiteral, not pressKey: the latter lowercases and
                // would undo the variant we just resolved.
                onKeyRightPressed: {
                    // A special key has no shifted variant to resolve.
                    if (kd.special) return
                    if (!numRow.rightClickShift) return
                    if (numRow.latchModeActive) return
                    keyboard.pressKeyLiteral(kd.shifted)
                    if (numRow.keyPreviewEnabled && numRow.previewFn)
                        numRow.previewFn(numKey, kd.shifted)
                }

                onKeyReleased: if (numRow.hidePreviewFn) numRow.hidePreviewFn()
            }
        }
    }
}
