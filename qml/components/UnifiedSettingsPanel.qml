import QtQuick 2.15
import QtQuick.Layouts 1.15
import QtQuick.Controls 2.15
import QtQuick.Window 2.15
import Qt.labs.platform 1.1 as Platform
import "../palette.js" as Palette

Item {
    id: unifiedSettings

    // Whether the prediction engine is there to act on.  The three
    // controls that write to it (Save Now, Clear Learned Data, pack
    // import) read this, and the label they show while it is false names
    // the state rather than leaving a live-looking button that does
    // nothing.  Error is not loading: nothing resolves it but Retry.
    readonly property bool predictionsReady:
        !keyboard || keyboard.predictionStatus === "ready"
    readonly property string notReadyLabel:
        keyboard && keyboard.predictionStatus === "error"
            ? "Suggestions unavailable (Retry on the keyboard)"
            : "Loading suggestions..."

    // Layout properties
    property bool showFunctionRow: false
    property bool showExtraFunctionRow: false
    property bool showNavigation: false
    property bool showNumpad: false
    property string currentTheme: "dark"
    property var themeData: ({})
    // Which Key Colours scheme paints the keycaps; see qml/palette.js.
    // Main.qml binds it; the default only matches its shipped default so
    // a standalone load of this panel does not show the wrong swatch.
    property string keyColorScheme: "mono"
    // The pickable schemes, in order of how much ink they spend. Names are
    // what the user sees, so they say what the scheme looks like rather
    // than what the code calls it.
    readonly property var keyColorSchemes: [
        { id: "off", name: "Default",
          blurb: "Keys are tinted by which part of the keyboard they sit on, the way they always have been." },
        { id: "mono", name: "Monochrome",
          blurb: "No hue at all. A key's job is a step lighter or darker than the letters." },
        { id: "twotone", name: "Two-Tone",
          blurb: "One boundary: keys that type a character, and keys that do something." },
        { id: "bands", name: "Function",
          blurb: "A colour per family. Modifiers, editing, navigation and the F-keys each get their own, rotated off this theme's accent." },
        { id: "ink", name: "Ink",
          blurb: "One flat keyboard. The colour is on the letter and a hairline under it, instead of the key." },
        { id: "signal", name: "Signal",
          blurb: "Flat except the three places a wrong click costs you: held modifiers, Backspace and Del, Enter." }
    ]
    property real windowOpacity: 1.0
    property bool snapToEdges: true
    property bool alwaysOnTop: true
    property string currentLayout: "qwerty"
    property bool compactView: false

    // Compact variants are selected by the "Compact view" toggle, not picked
    // directly — surfacing them here would let the user choose a letter
    // arrangement and a density from the same control and get a contradiction.
    property var pickableLayouts: {
        var all = keyboard ? keyboard.getAvailableLayouts() : []
        var out = []
        for (var i = 0; i < all.length; i++)
            if (all[i].id.indexOf("-compact") === -1) out.push(all[i])
        return out
    }
    property bool audioEnabled: false

    // Suggestions
    property bool suggestionsEnabled: true
    property int predictionCount: 8
    property bool autoSpaceAfterPunctuation: true
    property bool intelligentSpacing: true
    property bool snippetDetection: true
    property bool autoCapitalizeAfterPunctuation: false
    property bool filterExplicit: true
    // Merge strategy -- see docs/architecture/HYBRID_MERGING.md.  "rank" is the
    // default and historical behaviour; the others are alternatives.
    property string mergeStrategy: "rank"

    // Data
    property bool autoSaveOnExit: true

    // Input methods
    property bool rightClickShift: true
    // Flash a preview bubble above a key showing the typed character.
    property bool keyPreviewEnabled: true
    property bool characterRepeat: true
    // Hold-to-repeat timing (ms).  Defaults must match KeyButton.qml.
    property int repeatDelay: 500
    property int repeatInterval: 120
    // Compatibility mode -- see KeyboardBridge.setCompatMode.  Covers
    // remote-desktop sessions and IDEs with always-on keystroke
    // interception (VS Code + forks, JetBrains family).
    property bool compatMode: false
    property bool compatAutoDetect: true

    // Debug
    property bool debugMode: false

    // Auto-update -- see src/updater.py
    property bool autoCheckUpdates: true
    // "Check now" feedback -- set to "checking" / "uptodate" / "" by parent
    property string updateStatus: ""
    // Running app version, surfaced in the Updates section so a user
    // (or you, debugging) can confirm what's actually installed.
    property string appVersion: ""
    // False only when the platform's password-field auto-detection has
    // no working backend this session (see KeyboardBridge.passwordDetectionAvailable).
    // Surfaced in the Privacy section so the user knows the manual
    // Learning toggle is their only protection. Defaults true so nothing
    // warns before the bridge connects.
    property bool passwordDetectionAvailable: true

    // Dictation (voice input) -- see src/dictation/.  Deepgram-backed;
    // the API key and everything else here lives outside appSettings,
    // same reasoning as the telemetry toggle: the parent owns the
    // source of truth and hands the current values down.
    property bool dictationEnabled: false
    property bool dictationAvailable: true      // false = this build/host has no audio
    property bool dictationHasKey: false
    property string dictationMaskedKey: ""
    property string dictationModel: "nova-3"
    property string dictationLanguage: "en"
    property string dictationDevice: ""          // "" = system default
    property var dictationDevices: []            // list of device description strings
    property var dictationModels: []             // [{id, label}]
    property var dictationLanguages: []          // [{id, label}]
    property int dictationMaxSeconds: 120
    property int dictationSilenceSeconds: 4
    property string dictationKeyterms: ""
    property bool dictationStreamInserts: true
    property bool dictationTypeIntoApp: true
    // AI cleanup / Write with AI / history (Anthropic-backed).  Same
    // arrangement: the parent pulls them from the bridge and hands them down;
    // the key itself is never here, only whether one is stored and a mask.
    property bool dictationHasAnthropicKey: false
    property string dictationMaskedAnthropicKey: ""
    property bool dictationCleanupEnabled: false
    property string dictationNumberFormat: "smart"
    property var dictationNumberFormats: []      // [{id, label}]
    property bool dictationWritingEnabled: false
    property string dictationWritingStyle: ""
    property string dictationSpeechNotes: ""
    property int dictationHistoryLimitMb: 200    // 0 = no limit
    property var dictationHistoryLimits: []      // MB choices, 0 last, see getDictationSettings()
    property double dictationHistoryUsageBytes: 0
    property var dictationHistoryRecovery: ({ files: 0, recordings: 0, bytes: 0 })
    property bool dictationHistoryEnabled: true
    property bool dictationAutoCopy: true
    property var dictationHistory: []            // newest page first, see getDictationHistoryPage()
    property int dictationHistoryCount: 0        // all saved runs, not just the page
    readonly property int dictationHistoryPageSize: 20
    property int dictationHistoryShown: 20       // how many the page asks for
    property string dictationPlayingId: ""       // "" = nothing playing
    // Id of the history entry whose Delete / "Clear all" is awaiting its
    // second tap.  "" = none, "*" = Clear all.
    property string dictationHistoryConfirm: ""

    // Drill-down navigation.  "home" shows the four category cards;
    // each other value shows that category's sub-view with a back
    // arrow.  The parent calls resetToHome() on window open so the
    // panel always lands on home, not whatever the user last visited.
    property string currentView: "home"

    function resetToHome() { currentView = "home" }

    // Open the Dictation page with its History section at the top of the
    // view.  The scroll waits a tick: switching view resets the Flickable to
    // the top, and the section's position is only known once the page has
    // laid out.
    function showDictationHistory() {
        currentView = "dictation"
        historyScrollPending = true
        historyScrollTimer.restart()
        Qt.callLater(unifiedSettings._scrollToHistory)
    }
    // Set while a scroll to History is owed.  The Flickable's content is not
    // laid out when the view switches (a hidden window lays out on its first
    // frame), so a single scroll lands on a short page and is clamped to 0.
    // The scroll is re-applied as the page grows, then given up on, so a
    // later layout change never drags the user back.
    property bool historyScrollPending: false
    function _scrollToHistory() {
        if (!historyScrollPending)
            return
        var y = dictationHistorySection.mapToItem(contentColumn, 0, 0).y
        var maxY = Math.max(0, flickArea.contentHeight - flickArea.height)
        flickArea.contentY = Math.max(0, Math.min(y, maxY))
    }
    Timer {
        id: historyScrollTimer
        interval: 500
        onTriggered: unifiedSettings.historyScrollPending = false
    }

    // The two halves of the key list.  A function rather than two
    // properties so the split is stated once; the binding that calls it
    // re-evaluates when `keyActionRows` changes, because QML tracks the
    // property reads a called function makes.
    function keyRowsFor(unbound) {
        var out = []
        for (var i = 0; i < keyActionRows.length; ++i) {
            if (!!keyActionRows[i].unbound === !!unbound)
                out.push(keyActionRows[i])
        }
        return out
    }

    // One row of the key list.  A shared Component rather than two copies
    // inside the two sections, which is the duplication this codebase
    // keeps paying for elsewhere.
    Component {
        id: keyActionRowDelegate

        Rectangle {
            id: keyRow
            Layout.fillWidth: true
            implicitHeight: keyRowContent.implicitHeight + 14
            radius: 6
            color: keyRowArea.containsMouse ? "#33333a" : "#28282c"
            // A programmed key is outlined rather than filled, the same
            // contrast argument the compact accent keys make: a fill this
            // size competes with the text sitting on it.
            border.color: modelData.programmed ? "#5fd0c8" : "#3c3c42"
            border.width: 1

            // What the row says, in priority order: the word the user put
            // on the cap, else what an untouched key does.  `detail` is
            // the bridge's own one-line description, so it never has to
            // be reproduced here.
            readonly property string primaryText: modelData.label !== ""
                ? modelData.label
                : qsTr("Sends %1").arg(modelData.name)
            readonly property string detailText:
                (modelData.detail !== "" && modelData.detail !== primaryText)
                    ? modelData.detail : ""

            RowLayout {
                id: keyRowContent
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                anchors.leftMargin: 10
                anchors.rightMargin: 10
                spacing: 10

                // Fixed width, so twenty-four rows scanned by eye share
                // one left edge for their text: F1 and F24 are three
                // characters apart and would otherwise stagger it.
                Rectangle {
                    Layout.preferredWidth: 38
                    Layout.preferredHeight: 22
                    radius: 4
                    color: modelData.programmed ? "#1e3a38" : "#33333a"
                    border.color: modelData.programmed ? "#5fd0c8" : "#45454c"
                    border.width: 1

                    Text {
                        anchors.centerIn: parent
                        text: modelData.name
                        textFormat: Text.PlainText
                        color: modelData.programmed ? "#8fe4dd" : "#9a9a9e"
                        font.pixelSize: 11
                        font.weight: Font.DemiBold
                    }
                }

                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 1

                    Text {
                        Layout.fillWidth: true
                        text: keyRow.primaryText
                        // The label is user-entered text, so it must not
                        // be sniffed for markup: see the AutoText note in
                        // GOTCHAS.
                        textFormat: Text.PlainText
                        color: modelData.programmed ? "#fff" : "#c8c8cc"
                        font.pixelSize: 13
                        elide: Text.ElideRight
                    }
                    Text {
                        Layout.fillWidth: true
                        visible: keyRow.detailText !== ""
                        text: keyRow.detailText
                        textFormat: Text.PlainText
                        color: "#8a8a8e"
                        font.pixelSize: 10
                        elide: Text.ElideRight
                    }
                }

                Text {
                    text: "\u203a"
                    color: keyRowArea.containsMouse ? "#5fd0c8" : "#666"
                    font.pixelSize: 20
                }
            }

            MouseArea {
                id: keyRowArea
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: unifiedSettings.editKeyRequested(modelData.keyId)
            }
        }
    }

    // One entry per programmable key, built by Main.qml: keyId, name,
    // label, detail, programmed, unbound.  Handed over as data rather
    // than queried here, because the detail line is a bridge call and
    // twenty-four of them behind bindings would re-query on every
    // unrelated property change.
    property var keyActionRows: []

    signal settingChanged(string setting, var value)
    // Program one key.  The editor lives on the keyboard window, not in
    // here: it is typed into with the OSK's own keys, and this window
    // cannot hold OS focus, so a text field in it cannot be typed into
    // at all (see the note on the Deepgram key field below).
    signal editKeyRequested(string keyId)
    signal checkForUpdatesNowRequested()
    signal closeRequested()
    signal showHelpRequested()
    signal showVisualizationRequested()
    // Opens the research-study window, which lives on the keyboard window
    // for the same reason the key-action editor and the Dashboard do: this
    // panel cannot type into it (see StudyWindow.qml's own note on why it
    // never uses edit mode either).
    signal showStudyRequested()

    Rectangle {
        anchors.fill: parent
        color: "#1e1e1e"
        radius: 10
        border.color: "#444"
        border.width: 1
        clip: true

        ColumnLayout {
            anchors.fill: parent
            anchors.margins: 14
            spacing: 0

            // -- Header / drag handle --
            Item {
                Layout.fillWidth: true
                Layout.preferredHeight: 36
                Layout.bottomMargin: 6

                MouseArea {
                    anchors.fill: parent
                    anchors.rightMargin: 34
                    anchors.leftMargin: unifiedSettings.currentView === "home" ? 0 : 34
                    cursorShape: Qt.SizeAllCursor
                    onPressed: {
                        var win = Window.window
                        if (win && win.startSystemMove) win.startSystemMove()
                    }
                }

                RowLayout {
                    anchors.fill: parent
                    spacing: 6

                    // Back arrow.  Only visible when drilled in; click
                    // returns to the home grid.  Kept separate from the
                    // close button so it doesn't visually compete with
                    // the dismiss action.
                    Rectangle {
                        Layout.preferredWidth: 28
                        Layout.preferredHeight: 26
                        radius: 5
                        visible: unifiedSettings.currentView !== "home"
                        color: backArea.containsMouse ? "#2a3a5a" : "transparent"

                        Text {
                            anchors.centerIn: parent
                            text: "‹"  // single left-pointing angle quote, looks like a back chevron
                            color: backArea.containsMouse ? "#cce" : "#aab"
                            font.pixelSize: 22
                        }

                        MouseArea {
                            id: backArea
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: unifiedSettings.currentView = "home"
                        }

                        ToolTip.visible: backArea.containsMouse
                        ToolTip.text: qsTr("Back to Settings")
                        ToolTip.delay: 400
                    }

                    Text {
                        text: {
                            switch (unifiedSettings.currentView) {
                                case "appearance": return qsTr("Appearance")
                                case "typing": return qsTr("Smart Typing")
                                case "fkeys": return qsTr("Function Keys")
                                case "dictation": return qsTr("Dictation")
                                case "model": return qsTr("Your Language Model")
                                case "data": return qsTr("Data & Privacy")
                                default: return "⚙ " + qsTr("Settings")
                            }
                        }
                        color: "#fff"
                        font.pixelSize: 16
                        font.bold: true
                    }

                    Item { Layout.fillWidth: true }

                    Rectangle {
                        Layout.preferredWidth: 26
                        Layout.preferredHeight: 26
                        radius: 5
                        color: closeArea.containsMouse ? "#5a2020" : "transparent"

                        Text {
                            anchors.centerIn: parent
                            text: "✕"
                            color: closeArea.containsMouse ? "#ff6666" : "#888"
                            font.pixelSize: 14
                        }

                        MouseArea {
                            id: closeArea
                            anchors.fill: parent
                            hoverEnabled: true
                            onClicked: unifiedSettings.closeRequested()
                        }
                    }
                }
            }

            Rectangle {
                Layout.fillWidth: true
                height: 1
                color: "#3a3a3a"
                Layout.bottomMargin: 4
            }

            // -- Scrollable content --
            Flickable {
                id: flickArea
                objectName: "settingsFlickable"
                Layout.fillWidth: true
                Layout.fillHeight: true
                contentWidth: width
                contentHeight: contentColumn.implicitHeight
                clip: true
                boundsBehavior: Flickable.StopAtBounds

                // Reset scroll to the top whenever the user drills into
                // a new sub-view.  Without this the new view would inherit
                // the previous view's scroll offset and could open mid-
                // section, which reads as a bug.
                Connections {
                    target: unifiedSettings
                    function onCurrentViewChanged() { flickArea.contentY = 0 }
                }

                // The other half of showDictationHistory(): follow the page
                // as it lays out.
                Connections {
                    target: flickArea
                    function onContentHeightChanged() { unifiedSettings._scrollToHistory() }
                }

                ScrollBar.vertical: ScrollBar {
                    // AsNeeded misbehaves in Qt 6 — sometimes shows the bar
                    // when contentHeight equals height (e.g. on the short
                    // home grid).  Drive it from an explicit overflow check.
                    policy: flickArea.contentHeight > flickArea.height + 1
                            ? ScrollBar.AlwaysOn
                            : ScrollBar.AlwaysOff
                    width: 8

                    contentItem: Rectangle {
                        radius: 4
                        color: parent.pressed ? "#aaa" : (parent.hovered ? "#888" : "#666")
                        Behavior on color { ColorAnimation { duration: 80 } }
                    }

                    background: Rectangle {
                        color: "#2a2a2a"
                        radius: 4
                    }
                }

                ColumnLayout {
                    id: contentColumn
                    width: flickArea.width - 12
                    spacing: 16

                    // ============================================================
                    // HOME view -- four category cards
                    // ============================================================
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 10
                        visible: unifiedSettings.currentView === "home"

                        // Category card factory.  Each card has a title,
                        // a subtitle listing what's inside, and a right-
                        // edge chevron to communicate "drill in".
                        Repeater {
                            model: [
                                {
                                    id: "appearance",
                                    title: qsTr("Appearance"),
                                    subtitle: qsTr("Panels shown, keyboard layout, theme, sound and opacity"),
                                    accent: "#6ab4ff"
                                },
                                {
                                    id: "typing",
                                    title: qsTr("Smart Typing"),
                                    subtitle: qsTr("Suggestions, prediction engine, input behaviour and timing"),
                                    accent: "#9eda6e"
                                },
                                {
                                    id: "fkeys",
                                    title: qsTr("Function Keys"),
                                    subtitle: qsTr("Show F1-F24, and give any key a shortcut or a phrase"),
                                    accent: "#5fd0c8"
                                },
                                {
                                    id: "dictation",
                                    title: qsTr("Dictation"),
                                    subtitle: qsTr("Voice input, microphone, transcription service"),
                                    accent: "#e8a13a"
                                },
                                {
                                    id: "model",
                                    title: qsTr("Your Language Model"),
                                    subtitle: qsTr("Vocabulary packs, learned words and your model dashboard"),
                                    accent: "#e0a85a"
                                },
                                {
                                    id: "data",
                                    title: qsTr("Data & Privacy"),
                                    subtitle: qsTr("Telemetry, updates, help and developer options"),
                                    accent: "#c98ee0"
                                }
                            ]

                            Rectangle {
                                id: catCard
                                Layout.fillWidth: true
                                implicitHeight: catContent.implicitHeight + 22
                                radius: 7
                                color: catArea.containsMouse ? "#33333a" : "#28282c"
                                border.color: catArea.containsMouse ? modelData.accent : "#3c3c42"
                                border.width: 1

                                Behavior on color { ColorAnimation { duration: 120 } }
                                Behavior on border.color { ColorAnimation { duration: 120 } }

                                RowLayout {
                                    id: catContent
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    anchors.verticalCenter: parent.verticalCenter
                                    anchors.leftMargin: 14
                                    anchors.rightMargin: 12
                                    spacing: 10

                                    // Accent stripe down the left edge --
                                    // colour-codes each category and
                                    // gives a faster scan than text alone.
                                    Rectangle {
                                        Layout.preferredWidth: 4
                                        Layout.preferredHeight: 38
                                        radius: 2
                                        color: modelData.accent
                                    }

                                    ColumnLayout {
                                        Layout.fillWidth: true
                                        spacing: 2

                                        Text {
                                            text: modelData.title
                                            color: "#fff"
                                            font.pixelSize: 14
                                            font.weight: Font.DemiBold
                                        }
                                        Text {
                                            text: modelData.subtitle
                                            color: "#9a9a9e"
                                            font.pixelSize: 11
                                            wrapMode: Text.WordWrap
                                            Layout.fillWidth: true
                                        }
                                    }

                                    Text {
                                        text: "›"  // single right-angle quote (chevron)
                                        color: catArea.containsMouse ? modelData.accent : "#666"
                                        font.pixelSize: 22
                                    }
                                }

                                MouseArea {
                                    id: catArea
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: unifiedSettings.currentView = modelData.id
                                }
                            }
                        }
                    }

                    // ============================================================
                    // APPEARANCE view -- panels, keyboard layout, theme, sound & opacity
                    // ============================================================
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 16
                        visible: unifiedSettings.currentView === "appearance"

                        // -- Panels (function row, navigation, numpad) --
                        SettingsSection {
                            title: "Panels"
                            Layout.fillWidth: true

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 4

                                // Compact View leads the section because it
                                // gates the two toggles under it: the nav
                                // cluster and numpad are the width compact
                                // exists to give back, so it forces them off
                                // and they read as disabled while it is on.
                                // Reading top-down makes that cause and
                                // effect obvious instead of leaving the user
                                // to discover why a toggle stopped working.
                                SettingsToggle {
                                    Layout.fillWidth: true
                                    text: "Compact View"
                                    description: "Denser 13×4 grid for small screens. "
                                               + "Symbols move to a ?123 layer; digits, "
                                               + "arrows, Home/End and PgUp/PgDn stay "
                                               + "visible. Turns off the side panels."
                                    checked: unifiedSettings.compactView
                                    onToggled: function(c) { unifiedSettings.settingChanged("compactView", c) }
                                }

                                // The two function-row toggles used to sit
                                // here.  They moved to the Function Keys
                                // category, which owns the whole feature:
                                // showing a row and deciding what is on it
                                // are one job, and a category named for the
                                // keys that cannot show them reads as a
                                // category with a hole in it.  What is left
                                // here is panel *layout*, which is what
                                // Compact View gates.
                                SettingsToggle {
                                    Layout.fillWidth: true
                                    enabled: !unifiedSettings.compactView
                                    text: "Navigation Keys"
                                    description: unifiedSettings.compactView
                                               ? "Not available in Compact View, which "
                                                 + "keeps its own arrow cluster."
                                               : ""
                                    checked: unifiedSettings.showNavigation
                                    onToggled: function(c) { unifiedSettings.settingChanged("navigation", c) }
                                }

                                SettingsToggle {
                                    Layout.fillWidth: true
                                    enabled: !unifiedSettings.compactView
                                    text: "Number Pad"
                                    description: unifiedSettings.compactView
                                               ? "Not available in Compact View."
                                               : ""
                                    checked: unifiedSettings.showNumpad
                                    onToggled: function(c) { unifiedSettings.settingChanged("numpad", c) }
                                }
                            }
                        }

                        // -- Keyboard Layout --
                        SettingsSection {
                            title: "Keyboard Layout"
                            Layout.fillWidth: true

                            Row {
                                spacing: 6

                                Repeater {
                                    model: unifiedSettings.pickableLayouts

                                    Rectangle {
                                        width: 72
                                        height: 28
                                        radius: 5
                                        color: unifiedSettings.currentLayout === modelData.id
                                               ? "#4a9eff" : (layoutBtnArea.containsMouse ? "#444" : "#333")
                                        border.color: unifiedSettings.currentLayout === modelData.id ? "#6ab4ff" : "#555"

                                        Text {
                                            anchors.centerIn: parent
                                            text: modelData.name
                                            color: unifiedSettings.currentLayout === modelData.id ? "#fff" : "#ccc"
                                            font.pixelSize: 11
                                            font.weight: Font.DemiBold
                                        }

                                        MouseArea {
                                            id: layoutBtnArea
                                            anchors.fill: parent
                                            hoverEnabled: true
                                            cursorShape: Qt.PointingHandCursor
                                            onClicked: unifiedSettings.settingChanged("layout", modelData.id)
                                        }
                                    }
                                }
                            }
                        }

                        // -- Theme --
                        SettingsSection {
                            title: "Theme"
                            Layout.fillWidth: true

                            Flow {
                                Layout.fillWidth: true
                                spacing: 6

                                Repeater {
                                    model: Object.keys(unifiedSettings.themeData)

                                    Column {
                                        spacing: 3
                                        property var t: unifiedSettings.themeData[modelData]
                                        property bool isCurrent: unifiedSettings.currentTheme === modelData

                                        Rectangle {
                                            width: 34
                                            height: 34
                                            radius: 7
                                            color: t.background
                                            border.color: isCurrent ? t.accent : themeMa.containsMouse ? "#888" : "#555"
                                            border.width: isCurrent ? 2 : 1
                                            anchors.horizontalCenter: parent.horizontalCenter

                                            // Show key color + text color as inner swatch
                                            Rectangle {
                                                anchors.centerIn: parent
                                                width: 16; height: 12; radius: 3
                                                color: t.keyColor
                                                Text {
                                                    anchors.centerIn: parent
                                                    text: isCurrent ? "✓" : "A"
                                                    color: t.textColor
                                                    font.pixelSize: 9
                                                    font.bold: true
                                                }
                                            }

                                            MouseArea {
                                                id: themeMa
                                                anchors.fill: parent
                                                hoverEnabled: true
                                                cursorShape: Qt.PointingHandCursor
                                                onClicked: unifiedSettings.settingChanged("theme", modelData)
                                            }
                                        }

                                        Text {
                                            text: t.name || modelData
                                            color: isCurrent ? "#ddd" : "#888"
                                            font.pixelSize: 9
                                            font.weight: isCurrent ? Font.DemiBold : Font.Normal
                                            anchors.horizontalCenter: parent.horizontalCenter
                                        }
                                    }
                                }
                            }
                        }

                        // -- Key Colours --
                        // Under Appearance rather than Smart Typing: the
                        // question it answers is "what should the keyboard
                        // look like", and every colour it offers is derived
                        // from the Theme picker directly above it, so the
                        // two belong in eyeshot of each other.
                        SettingsSection {
                            title: "Key Colours"
                            Layout.fillWidth: true

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 6

                                Text {
                                    Layout.fillWidth: true
                                    text: "Colour a key by what it does. Every colour is derived from the theme above, so each scheme looks different on each theme."
                                    color: "#888"
                                    font.pixelSize: 11
                                    wrapMode: Text.WordWrap
                                    textFormat: Text.PlainText
                                }

                                Flow {
                                    Layout.fillWidth: true
                                    spacing: 6

                                    Repeater {
                                        model: unifiedSettings.keyColorSchemes

                                        Column {
                                            spacing: 3
                                            property var sch: modelData
                                            property bool isCurrent: unifiedSettings.keyColorScheme === sch.id
                                            property var t: unifiedSettings.themeData[unifiedSettings.currentTheme]
                                                            || unifiedSettings.themeData["dark"] || ({})
                                            // The real table the keyboard
                                            // would paint with, so a swatch
                                            // cannot promise a colour the
                                            // board does not produce.
                                            property var map: (t && t.keyColor)
                                                ? Palette.roleMap(sch.id, Palette.hex(t.keyColor),
                                                                  Palette.hex(t.background),
                                                                  Palette.hex(t.textColor),
                                                                  Palette.hex(t.accent))
                                                : null

                                            Rectangle {
                                                width: 100
                                                height: 34
                                                radius: 7
                                                color: t.background || "#1a1a1a"
                                                border.color: isCurrent ? (t.accent || "#4a9eff")
                                                            : schemeMa.containsMouse ? "#888" : "#555"
                                                border.width: isCurrent ? 2 : 1
                                                anchors.horizontalCenter: parent.horizontalCenter

                                                // One keycap per role the
                                                // schemes actually differ
                                                // on: a letter, a modifier,
                                                // a destructive key, Enter,
                                                // an arrow.
                                                Row {
                                                    anchors.centerIn: parent
                                                    spacing: 2

                                                    Repeater {
                                                        model: ["alpha", "mod", "kill", "commit", "nav"]

                                                        Rectangle {
                                                            width: 16
                                                            height: 20
                                                            radius: 3
                                                            color: map ? map[modelData].fill : (t.keyColor || "#3a3a3a")

                                                            Text {
                                                                anchors.centerIn: parent
                                                                text: "A"
                                                                textFormat: Text.PlainText
                                                                color: map ? map[modelData].ink : (t.textColor || "#e0e0e0")
                                                                font.pixelSize: 9
                                                                font.bold: true
                                                            }

                                                            // The role stripe,
                                                            // which only the Ink
                                                            // scheme draws.
                                                            Rectangle {
                                                                visible: map && map[modelData].bar.a > 0
                                                                anchors.left: parent.left
                                                                anchors.right: parent.right
                                                                anchors.bottom: parent.bottom
                                                                anchors.margins: 2
                                                                height: 2
                                                                radius: 1
                                                                color: map ? map[modelData].bar : "transparent"
                                                            }
                                                        }
                                                    }
                                                }

                                                MouseArea {
                                                    id: schemeMa
                                                    anchors.fill: parent
                                                    hoverEnabled: true
                                                    cursorShape: Qt.PointingHandCursor
                                                    onClicked: unifiedSettings.settingChanged("keyColorScheme", sch.id)
                                                }
                                            }

                                            Text {
                                                text: sch.name
                                                textFormat: Text.PlainText
                                                color: isCurrent ? "#ddd" : "#888"
                                                font.pixelSize: 9
                                                font.weight: isCurrent ? Font.DemiBold : Font.Normal
                                                anchors.horizontalCenter: parent.horizontalCenter
                                            }
                                        }
                                    }
                                }

                                // One blurb for the selected scheme rather
                                // than six on the cards: six will not fit
                                // beside a 100 px swatch and would turn the
                                // picker into a wall of text.
                                Text {
                                    Layout.fillWidth: true
                                    text: {
                                        var list = unifiedSettings.keyColorSchemes
                                        for (var i = 0; i < list.length; i++)
                                            if (list[i].id === unifiedSettings.keyColorScheme)
                                                return list[i].blurb
                                        return ""
                                    }
                                    color: "#aaa"
                                    font.pixelSize: 11
                                    wrapMode: Text.WordWrap
                                    textFormat: Text.PlainText
                                }
                            }
                        }

                        // -- Sound & Opacity --
                        // Renamed from "Appearance" since the parent
                        // category is called "Appearance" now.  Keep the
                        // audio toggle and the opacity slider together
                        // because they're both "the keyboard's physical
                        // presence" knobs (how loud, how visible).
                        SettingsSection {
                            title: "Sound & Opacity"
                            Layout.fillWidth: true

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 4

                                SettingsToggle {
                                    Layout.fillWidth: true
                                    text: "Key Click Sound"
                                    checked: unifiedSettings.audioEnabled
                                    onToggled: function(c) { unifiedSettings.settingChanged("audio", c) }
                                }

                                // Opacity slider
                                Item {
                                    Layout.fillWidth: true
                                    implicitHeight: 28

                                    RowLayout {
                                        anchors.fill: parent
                                        anchors.leftMargin: 4
                                        anchors.rightMargin: 4
                                        spacing: 8

                                        Text {
                                            text: "Opacity"
                                            color: "#c0c0c0"
                                            font.pixelSize: 12
                                        }

                                        Slider {
                                            id: opacitySlider
                                            Layout.fillWidth: true
                                            from: 0.3
                                            to: 1.0
                                            stepSize: 0.05
                                            value: unifiedSettings.windowOpacity

                                            background: Rectangle {
                                                x: opacitySlider.leftPadding
                                                y: opacitySlider.topPadding + opacitySlider.availableHeight / 2 - height / 2
                                                width: opacitySlider.availableWidth
                                                height: 4
                                                radius: 2
                                                color: "#333"

                                                Rectangle {
                                                    width: opacitySlider.visualPosition * parent.width
                                                    height: parent.height
                                                    radius: 2
                                                    color: "#4a9eff"
                                                }
                                            }

                                            handle: Rectangle {
                                                x: opacitySlider.leftPadding + opacitySlider.visualPosition * (opacitySlider.availableWidth - width)
                                                y: opacitySlider.topPadding + opacitySlider.availableHeight / 2 - height / 2
                                                width: 14
                                                height: 14
                                                radius: 7
                                                color: opacitySlider.pressed ? "#fff" : "#ddd"
                                            }

                                            onMoved: unifiedSettings.settingChanged("windowOpacity", value)
                                        }

                                        Text {
                                            text: Math.round(opacitySlider.value * 100) + "%"
                                            color: "#fff"
                                            font.pixelSize: 11
                                            Layout.preferredWidth: 32
                                            horizontalAlignment: Text.AlignRight
                                        }
                                    }
                                }
                            }
                        }

                        // -- Window --
                        SettingsSection {
                            title: "Window"
                            Layout.fillWidth: true

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 4

                                SettingsToggle {
                                    Layout.fillWidth: true
                                    text: "Snap to Screen Edges"
                                    description: "When you move the keyboard, "
                                               + "let it jump flush to an edge "
                                               + "of the screen, or to the "
                                               + "middle, once it gets close."
                                    checked: unifiedSettings.snapToEdges
                                    onToggled: function(c) { unifiedSettings.settingChanged("snapToEdges", c) }
                                }

                                SettingsToggle {
                                    Layout.fillWidth: true
                                    text: "Always on Top"
                                    description: "Keep the keyboard above other "
                                               + "windows. When off, it can go "
                                               + "behind other apps; click it "
                                               + "to bring it back."
                                    checked: unifiedSettings.alwaysOnTop
                                    onToggled: function(c) { unifiedSettings.settingChanged("alwaysOnTop", c) }
                                }
                            }
                        }
                    }

                    // ============================================================
                    // SMART TYPING view -- suggestions, engine, input
                    // ============================================================
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 16
                        visible: unifiedSettings.currentView === "typing"

                        // -- Suggestions --
                        SettingsSection {
                            title: "Suggestions"
                            Layout.fillWidth: true

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 4

                                SettingsToggle {
                                    Layout.fillWidth: true
                                    text: "Show Suggestions"
                                    checked: unifiedSettings.suggestionsEnabled
                                    onToggled: function(c) { unifiedSettings.settingChanged("suggestions", c) }
                                }

                                SettingsToggle {
                                    Layout.fillWidth: true
                                    text: "Auto-Space After Punctuation"
                                    checked: unifiedSettings.autoSpaceAfterPunctuation
                                    onToggled: function(c) { unifiedSettings.settingChanged("autoSpaceAfterPunctuation", c) }
                                }

                                // Sits directly under the toggle it modifies:
                                // it does nothing unless auto-space is on.
                                SettingsToggle {
                                    Layout.fillWidth: true
                                    text: "Intelligent Spacing"
                                    description: unifiedSettings.autoSpaceAfterPunctuation
                                        ? "Skip the auto-space inside emails, links and numbers"
                                        : "Needs Auto-Space After Punctuation"
                                    enabled: unifiedSettings.autoSpaceAfterPunctuation
                                    checked: unifiedSettings.intelligentSpacing
                                    onToggled: function(c) { unifiedSettings.settingChanged("intelligentSpacing", c) }
                                }

                                SettingsToggle {
                                    Layout.fillWidth: true
                                    text: "Auto-Capitalize After Punctuation"
                                    checked: unifiedSettings.autoCapitalizeAfterPunctuation
                                    onToggled: function(c) { unifiedSettings.settingChanged("autoCapitalizeAfterPunctuation", c) }
                                }

                                SettingsToggle {
                                    Layout.fillWidth: true
                                    text: "Filter Explicit Words"
                                    description: "Keep explicit words out of suggestions. They can still be typed."
                                    checked: unifiedSettings.filterExplicit
                                    onToggled: function(c) { unifiedSettings.settingChanged("filterExplicit", c) }
                                }

                                // Prediction count
                                Item {
                                    Layout.fillWidth: true
                                    implicitHeight: 28

                                    Rectangle {
                                        anchors.fill: parent
                                        radius: 4
                                        color: "transparent"

                                        RowLayout {
                                            anchors.fill: parent
                                            anchors.leftMargin: 4
                                            anchors.rightMargin: 4
                                            spacing: 8

                                            Text {
                                                text: "Max Suggestions"
                                                color: "#c0c0c0"
                                                font.pixelSize: 12
                                                Layout.fillWidth: true
                                            }

                                            Rectangle {
                                                width: 24; height: 22; radius: 4
                                                color: countDownArea.containsMouse ? "#444" : "#333"
                                                Text { anchors.centerIn: parent; text: "−"; color: "#ccc"; font.pixelSize: 14 }
                                                MouseArea {
                                                    id: countDownArea
                                                    anchors.fill: parent; hoverEnabled: true
                                                    onClicked: {
                                                        var n = Math.max(3, unifiedSettings.predictionCount - 1)
                                                        unifiedSettings.settingChanged("predictionCount", n)
                                                    }
                                                }
                                            }

                                            Text {
                                                text: unifiedSettings.predictionCount
                                                color: "#fff"
                                                font.pixelSize: 13
                                                font.bold: true
                                                horizontalAlignment: Text.AlignHCenter
                                                Layout.preferredWidth: 20
                                            }

                                            Rectangle {
                                                width: 24; height: 22; radius: 4
                                                color: countUpArea.containsMouse ? "#444" : "#333"
                                                Text { anchors.centerIn: parent; text: "+"; color: "#ccc"; font.pixelSize: 14 }
                                                MouseArea {
                                                    id: countUpArea
                                                    anchors.fill: parent; hoverEnabled: true
                                                    onClicked: {
                                                        var n = Math.min(10, unifiedSettings.predictionCount + 1)
                                                        unifiedSettings.settingChanged("predictionCount", n)
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }

                        // -- Suggestion Engine --
                        // Picks the formula used to merge candidate words from
                        // the n-gram, PPM, and fuzzy predictors.  Default is
                        // "rank" -- the historical rank-based fusion every
                        // existing user has been on.  See docs/architecture/HYBRID_MERGING.md
                        // for the trade-offs.
                        SettingsSection {
                            title: "Suggestion Engine"
                            Layout.fillWidth: true

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 4

                                Repeater {
                                    model: [
                                        {
                                            id: "rank",
                                            name: "Default",
                                            desc: "Original behaviour -- ranks by source position.",
                                            tooltip: "Sums weight / (rank + 1) from each source.\nIgnores how confident each predictor is -- only positional rank matters.\nA 99%-confident #1 contributes the same as a 51%-confident #1.\nCheap, predictable, and what every existing user has been on."
                                        },
                                        {
                                            id: "rrf",
                                            name: "Consensus boost",
                                            desc: "Words multiple sources agree on rank higher.",
                                            tooltip: "Reciprocal Rank Fusion: weight / (60 + rank + 1).\nThe k=60 constant shrinks the #1 vs #2 gap from 2x to ~1.02x,\nso words that show up in multiple sources at modest rank can\nbeat words that lead in only one source. Try this if predictions\nfeel like they're shouting one source's pick over the others."
                                        },
                                        {
                                            id: "linear",
                                            name: "Confidence-weighted",
                                            desc: "Use each source's actual confidence, not just its rank.",
                                            tooltip: "Probability-space linear interpolation: Σ wᵢ · Pᵢ(w).\nEach source's raw scores are normalised to a sum-to-1\ndistribution before combining, so a very confident pick\ncontributes more than a barely-above-#2 pick. Defers to\nwhichever source is most sure on a given word.\nWhat Presage's MeritocracyCombiner ships."
                                        },
                                        {
                                            id: "loglinear",
                                            name: "Multiplicative",
                                            desc: "Strict -- favours words that score well in every source.",
                                            tooltip: "Log-linear: Π Pᵢ(w)^wᵢ.\nThe per-source weights become exponents -- a word that scores\nwell in every source wins, a word missing from one takes a heavy\n(but bounded) penalty. Fewer, surer suggestions; lower recall.\nKlakow (1998) showed log-linear beats linear interpolation by\n~20% relative perplexity on n-gram smoothing."
                                        }
                                    ]

                                    Rectangle {
                                        id: engineCard
                                        Layout.fillWidth: true
                                        height: 44
                                        radius: 5
                                        property bool isCurrent: unifiedSettings.mergeStrategy === modelData.id
                                        color: isCurrent
                                               ? "#2d4a7a"
                                               : (engineBtnArea.containsMouse ? "#3a3a3a" : "#2a2a2a")
                                        border.color: isCurrent ? "#6ab4ff" : "#444"
                                        border.width: isCurrent ? 2 : 1

                                        ColumnLayout {
                                            anchors.fill: parent
                                            anchors.leftMargin: 10
                                            anchors.rightMargin: 10
                                            spacing: 1

                                            Text {
                                                text: modelData.name
                                                color: engineCard.isCurrent ? "#fff" : "#ddd"
                                                font.pixelSize: 12
                                                font.weight: Font.DemiBold
                                            }
                                            Text {
                                                text: modelData.desc
                                                color: engineCard.isCurrent ? "#cfe0ff" : "#888"
                                                font.pixelSize: 10
                                                wrapMode: Text.WordWrap
                                                Layout.fillWidth: true
                                            }
                                        }

                                        MouseArea {
                                            id: engineBtnArea
                                            anchors.fill: parent
                                            hoverEnabled: true
                                            cursorShape: Qt.PointingHandCursor
                                            onClicked: unifiedSettings.settingChanged("mergeStrategy", modelData.id)
                                        }

                                        // Hover tooltip -- reveals the full explanation
                                        // (formula + when to use it) without crowding
                                        // the always-visible card.  Same delay as the
                                        // truncated-pill tooltip in Main.qml so OSK
                                        // hover behaviour stays consistent.
                                        ToolTip.visible: engineBtnArea.containsMouse
                                        ToolTip.text: modelData.tooltip
                                        ToolTip.delay: 400
                                    }
                                }
                            }
                        }

                        // -- Input --
                        SettingsSection {
                            title: "Input"
                            Layout.fillWidth: true

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 4

                                SettingsToggle {
                                    Layout.fillWidth: true
                                    text: "Right-Click for Shifted Character"
                                    checked: unifiedSettings.rightClickShift
                                    onToggled: function(c) { unifiedSettings.settingChanged("rightClickShift", c) }
                                }

                                SettingsToggle {
                                    Layout.fillWidth: true
                                    text: "Show Key Preview Popup"
                                    checked: unifiedSettings.keyPreviewEnabled
                                    onToggled: function(c) { unifiedSettings.settingChanged("keyPreview", c) }
                                }

                                // On by default. The repeat only starts
                                // after at least 800 ms of deliberate hold,
                                // so a slow release does not double a
                                // letter. That 800 ms is a *floor*
                                // (`repeatArmFloorMs` on the character
                                // keys), not the repeat delay plus the
                                // warm-up grace: the delay below is a user
                                // setting that goes down to 300 ms, and
                                // read as arithmetic this comment was only
                                // true at the default. The floor applies to
                                // letters and digits alone, so lowering the
                                // delay still makes Backspace responsive.
                                // Off is still here for anyone whose grip
                                // makes even that a hazard.
                                SettingsToggle {
                                    Layout.fillWidth: true
                                    text: "Hold a Letter to Repeat It"
                                    checked: unifiedSettings.characterRepeat
                                    onToggled: function(c) { unifiedSettings.settingChanged("characterRepeat", c) }
                                }

                                // Compatibility Mode has three meaningful
                                // states (Off / Auto / Always On) living
                                // behind two booleans (`compatMode` =
                                // manual force-on, `compatAutoDetect` =
                                // auto-detect on focus change).  Effective
                                // on-state is
                                // `manual OR (auto_enabled AND auto_active)`.
                                // The two-toggle UI was confusing because it
                                // exposed the boolean composition, not the
                                // user-visible state.  Collapse to a single
                                // 3-card picker; on click set both booleans
                                // unambiguously so toggling Always->Off
                                // doesn't leave auto-detect silently armed.
                                Item {
                                    Layout.fillWidth: true
                                    implicitHeight: 28

                                    Text {
                                        anchors.verticalCenter: parent.verticalCenter
                                        anchors.left: parent.left
                                        anchors.leftMargin: 4
                                        text: "Compatibility Mode"
                                        color: "#c0c0c0"
                                        font.pixelSize: 12
                                    }
                                }

                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 6

                                    Repeater {
                                        model: [
                                            {
                                                id: "off",
                                                name: "Off",
                                                desc: "Predictions inserted with the fast suffix-only path everywhere.",
                                                tooltip: "Lowest-latency insertion, but can produce duplicate or scrambled text inside remote-desktop windows (TeamViewer, RDP, VNC) and IDEs that intercept keystrokes (VS Code, JetBrains).\nPick this only if you never type into those apps."
                                            },
                                            {
                                                id: "auto",
                                                name: "Auto (recommended)",
                                                desc: "Switches to the safer backspace+retype path when a known problem app has focus.",
                                                tooltip: "Detects remote-desktop clients (TeamViewer/RDP/VNC/AnyDesk) and IDEs with always-on keystroke interception (VS Code + Monaco forks, JetBrains family) and switches prediction insertion to BackSpace x N + retype while they're focused. Other apps keep the fast path. The detection list lives in _COMPAT_PROCESS_NAMES in keyboard_bridge.py."
                                            },
                                            {
                                                id: "always",
                                                name: "Always On",
                                                desc: "Forces backspace+retype everywhere. Pick this if Auto misses your app.",
                                                tooltip: "Use the BackSpace x N + retype path on every prediction click and every space-time autocorrect, regardless of which app has focus. Slightly more visible flicker on long words, but immune to keystroke-reordering issues. Pick this if you're using a remote-desktop tool or IDE that Auto doesn't recognise."
                                            }
                                        ]

                                        Rectangle {
                                            id: compatCard
                                            Layout.fillWidth: true
                                            // Auto-size to content so descriptions
                                            // that wrap onto a second line aren't
                                            // clipped.  10 px vertical padding on
                                            // each side matches the merge-strategy
                                            // cards visually for short descs while
                                            // letting longer ones grow.
                                            implicitHeight: compatCardContent.implicitHeight + 20
                                            radius: 5
                                            property string currentChoice: unifiedSettings.compatMode
                                                                           ? "always"
                                                                           : (unifiedSettings.compatAutoDetect ? "auto" : "off")
                                            property bool isCurrent: currentChoice === modelData.id
                                            color: isCurrent
                                                   ? "#2d4a7a"
                                                   : (compatBtnArea.containsMouse ? "#3a3a3a" : "#2a2a2a")
                                            border.color: isCurrent ? "#6ab4ff" : "#444"
                                            border.width: isCurrent ? 2 : 1

                                            ColumnLayout {
                                                id: compatCardContent
                                                anchors.left: parent.left
                                                anchors.right: parent.right
                                                anchors.verticalCenter: parent.verticalCenter
                                                anchors.leftMargin: 10
                                                anchors.rightMargin: 10
                                                spacing: 2

                                                Text {
                                                    text: modelData.name
                                                    color: compatCard.isCurrent ? "#fff" : "#ddd"
                                                    font.pixelSize: 12
                                                    font.weight: Font.DemiBold
                                                }
                                                Text {
                                                    text: modelData.desc
                                                    color: compatCard.isCurrent ? "#cfe0ff" : "#888"
                                                    font.pixelSize: 10
                                                    wrapMode: Text.WordWrap
                                                    Layout.fillWidth: true
                                                }
                                            }

                                            MouseArea {
                                                id: compatBtnArea
                                                anchors.fill: parent
                                                hoverEnabled: true
                                                cursorShape: Qt.PointingHandCursor
                                                onClicked: {
                                                    // Always set BOTH booleans so a transition
                                                    // like Always->Off doesn't leave auto-detect
                                                    // silently armed.
                                                    if (modelData.id === "off") {
                                                        unifiedSettings.settingChanged("compatMode", false)
                                                        unifiedSettings.settingChanged("compatAutoDetect", false)
                                                    } else if (modelData.id === "auto") {
                                                        unifiedSettings.settingChanged("compatMode", false)
                                                        unifiedSettings.settingChanged("compatAutoDetect", true)
                                                    } else { // "always"
                                                        unifiedSettings.settingChanged("compatMode", true)
                                                        unifiedSettings.settingChanged("compatAutoDetect", false)
                                                    }
                                                }
                                            }

                                            ToolTip.visible: compatBtnArea.containsMouse
                                            ToolTip.text: modelData.tooltip
                                            ToolTip.delay: 400
                                        }
                                    }
                                }

                                // Hold-to-repeat delay -- the threshold below
                                // which a press counts as a single click.
                                // Range 300-1500 ms in 100 ms steps.  Slow-
                                // motor users can crank up the delay to
                                // eliminate accidental double-keystrokes.
                                Item {
                                    Layout.fillWidth: true
                                    implicitHeight: 28

                                    RowLayout {
                                        anchors.fill: parent
                                        anchors.leftMargin: 4
                                        anchors.rightMargin: 4
                                        spacing: 8

                                        Text {
                                            text: "Wait before auto-repeat"
                                            color: "#c0c0c0"
                                            font.pixelSize: 12
                                            Layout.fillWidth: true
                                        }

                                        Rectangle {
                                            width: 24; height: 22; radius: 4
                                            color: delayDownArea.containsMouse ? "#444" : "#333"
                                            Text { anchors.centerIn: parent; text: "−"; color: "#ccc"; font.pixelSize: 14 }
                                            MouseArea {
                                                id: delayDownArea
                                                anchors.fill: parent; hoverEnabled: true
                                                onClicked: {
                                                    var n = Math.max(300, unifiedSettings.repeatDelay - 100)
                                                    unifiedSettings.settingChanged("repeatDelay", n)
                                                }
                                            }
                                        }

                                        Text {
                                            text: unifiedSettings.repeatDelay + " ms"
                                            color: "#fff"
                                            font.pixelSize: 12
                                            horizontalAlignment: Text.AlignHCenter
                                            Layout.preferredWidth: 56
                                        }

                                        Rectangle {
                                            width: 24; height: 22; radius: 4
                                            color: delayUpArea.containsMouse ? "#444" : "#333"
                                            Text { anchors.centerIn: parent; text: "+"; color: "#ccc"; font.pixelSize: 14 }
                                            MouseArea {
                                                id: delayUpArea
                                                anchors.fill: parent; hoverEnabled: true
                                                onClicked: {
                                                    var n = Math.min(1500, unifiedSettings.repeatDelay + 100)
                                                    unifiedSettings.settingChanged("repeatDelay", n)
                                                }
                                            }
                                        }
                                    }
                                }

                                // Hold-to-repeat interval -- cadence between
                                // repeats once auto-repeat has started.
                                // Range 60-300 ms in 20 ms steps.  Lower =
                                // faster repeat (good for bulk delete);
                                // higher = slower (good if you overshoot).
                                Item {
                                    Layout.fillWidth: true
                                    implicitHeight: 28

                                    RowLayout {
                                        anchors.fill: parent
                                        anchors.leftMargin: 4
                                        anchors.rightMargin: 4
                                        spacing: 8

                                        Text {
                                            text: "Time between repeats"
                                            color: "#c0c0c0"
                                            font.pixelSize: 12
                                            Layout.fillWidth: true
                                        }

                                        Rectangle {
                                            width: 24; height: 22; radius: 4
                                            color: rateDownArea.containsMouse ? "#444" : "#333"
                                            Text { anchors.centerIn: parent; text: "−"; color: "#ccc"; font.pixelSize: 14 }
                                            MouseArea {
                                                id: rateDownArea
                                                anchors.fill: parent; hoverEnabled: true
                                                onClicked: {
                                                    // - decreases the displayed ms value (faster repeats).
                                                    // Both rows now follow "+ raises the number, - lowers it."
                                                    var n = Math.max(60, unifiedSettings.repeatInterval - 20)
                                                    unifiedSettings.settingChanged("repeatInterval", n)
                                                }
                                            }
                                        }

                                        Text {
                                            text: unifiedSettings.repeatInterval + " ms"
                                            color: "#fff"
                                            font.pixelSize: 12
                                            horizontalAlignment: Text.AlignHCenter
                                            Layout.preferredWidth: 56
                                        }

                                        Rectangle {
                                            width: 24; height: 22; radius: 4
                                            color: rateUpArea.containsMouse ? "#444" : "#333"
                                            Text { anchors.centerIn: parent; text: "+"; color: "#ccc"; font.pixelSize: 14 }
                                            MouseArea {
                                                id: rateUpArea
                                                anchors.fill: parent; hoverEnabled: true
                                                onClicked: {
                                                    // + raises the displayed ms value (slower repeats).
                                                    var n = Math.min(300, unifiedSettings.repeatInterval + 20)
                                                    unifiedSettings.settingChanged("repeatInterval", n)
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }

                    // ============================================================
                    // YOUR LANGUAGE MODEL view -- viz, vocab packs, prediction model
                    // ============================================================
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 16
                        visible: unifiedSettings.currentView === "model"

                        // Standalone "Open Dashboard" button -- the
                        // visualization window is the marquee tool here,
                        // so it gets the top spot rather than burying
                        // inside a Section.
                        Rectangle {
                            Layout.fillWidth: true
                            implicitHeight: 38
                            radius: 6
                            color: vizBtnArea.containsMouse ? "#3a3a5a" : "#2a2a3a"
                            border.color: "#4a4a6a"
                            border.width: 1

                            Text {
                                anchors.centerIn: parent
                                text: "Open Dashboard →"
                                color: vizBtnArea.containsMouse ? "#cce" : "#aab"
                                font.pixelSize: 13
                                font.weight: Font.DemiBold
                            }

                            MouseArea {
                                id: vizBtnArea
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: unifiedSettings.showVisualizationRequested()
                            }
                        }

                        Text {
                            Layout.fillWidth: true
                            text: "Word cloud, word flow, and analytics for the words you've taught the keyboard."
                            color: "#888"
                            font.pixelSize: 10
                            wrapMode: Text.WordWrap
                        }

                        // -- Vocabulary Packs --
                        // Built-in packs (medical / programming / etc.)
                        // were dropped: each was 200-400 words, way too
                        // thin to compete with the engine's organic
                        // learning, and the disable path didn't fully
                        // undo the predictor injection.  The system is
                        // now import-only -- power users with a real
                        // domain wordlist can drop a folder in.  Any
                        // packs they import appear as toggles below;
                        // the empty state is just the Import button +
                        // a one-line note about the format.
                        SettingsSection {
                            title: "Vocabulary Packs"
                            Layout.fillWidth: true

                            ColumnLayout {
                                id: vocabColumn
                                objectName: "vocabularyPackSettings"
                                Layout.fillWidth: true
                                spacing: 4

                                property var availablePacks: []
                                property var enabledPacks: []
                                property string packsDir: ""
                                property string importStatus: ""

                                function refresh() {
                                    if (!keyboard) return
                                    availablePacks = keyboard.getAvailablePacks()
                                    enabledPacks = keyboard.getEnabledPacks()
                                    packsDir = keyboard.getUserPacksDir()
                                }

                                Component.onCompleted: refresh()

                                Connections {
                                    target: keyboard
                                    function onPredictionStatusChanged() { vocabColumn.refresh() }
                                }

                                // Empty-state explainer.  Visible only
                                // when nothing has been imported yet.
                                Text {
                                    Layout.fillWidth: true
                                    visible: vocabColumn.availablePacks.length === 0
                                    text: "No vocabulary packs imported yet. A pack is a folder containing dictionary.txt (one word per line), with optional bigrams.txt and trigrams.txt for word-pair / triple boosts."
                                    color: "#888"
                                    font.pixelSize: 10
                                    wrapMode: Text.WordWrap
                                }

                                // Imported-pack toggles.  Driven by
                                // getAvailablePacks() so the list grows
                                // automatically as the user imports more.
                                Repeater {
                                    model: vocabColumn.availablePacks

                                    SettingsToggle {
                                        Layout.fillWidth: true
                                        text: modelData.name + " (" + modelData.words + " words)"
                                        checked: vocabColumn.enabledPacks.indexOf(modelData.id) >= 0

                                        onToggled: function(c) {
                                            if (!keyboard) return
                                            if (c)
                                                keyboard.enableVocabularyPack(modelData.id)
                                            else
                                                keyboard.disableVocabularyPack(modelData.id)
                                            vocabColumn.enabledPacks = keyboard.getEnabledPacks()
                                        }
                                    }
                                }

                                // Import custom pack
                                Rectangle {
                                    Layout.fillWidth: true
                                    Layout.topMargin: 6
                                    implicitHeight: 30
                                    radius: 5
                                    color: importPackArea.containsMouse ? "#3a3a5a" : "#2a2a3a"
                                    border.color: "#4a4a6a"

                                    Text {
                                        anchors.centerIn: parent
                                        text: vocabColumn.importStatus || "Import Custom Pack…"
                                        color: vocabColumn.importStatus ? "#aaffaa" : "#aaaaff"
                                        font.pixelSize: 12
                                    }

                                    // A valid folder picked before the engine
                                    // is ready used to come back as "Failed
                                    // (needs dictionary.txt)", a wrong
                                    // diagnosis of a good pack, because the
                                    // bridge returns an empty id for both.
                                    // Say why instead of opening the dialog.
                                    MouseArea {
                                        id: importPackArea
                                        anchors.fill: parent
                                        hoverEnabled: true
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: {
                                            if (unifiedSettings.predictionsReady) {
                                                packFolderDialog.open()
                                            } else {
                                                vocabColumn.importStatus = unifiedSettings.notReadyLabel
                                                importStatusTimer.restart()
                                            }
                                        }
                                    }

                                    Timer {
                                        id: importStatusTimer
                                        interval: 3000
                                        onTriggered: vocabColumn.importStatus = ""
                                    }
                                }

                                Platform.FolderDialog {
                                    id: packFolderDialog
                                    title: "Select vocabulary pack folder"
                                    onAccepted: {
                                        if (keyboard) {
                                            var path = folder.toString().replace("file:///", "")
                                            var packId = keyboard.importVocabularyPack(path)
                                            if (packId) {
                                                vocabColumn.importStatus = "Imported: " + packId
                                                vocabColumn.refresh()
                                            } else {
                                                vocabColumn.importStatus = "Failed (needs dictionary.txt)"
                                            }
                                            importStatusTimer.restart()
                                        }
                                    }
                                }

                                Text {
                                    text: "Custom packs: " + vocabColumn.packsDir
                                    color: "#666"
                                    font.pixelSize: 9
                                    wrapMode: Text.WrapAnywhere
                                    Layout.fillWidth: true
                                }
                            }
                        }

                        // -- Prediction Model (auto-save / save now / clear) --
                        SettingsSection {
                            title: "Prediction Model"
                            Layout.fillWidth: true

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 6

                                Text {
                                    text: "Your learned words and phrases. Settings (layout, theme, etc.) save automatically."
                                    color: "#888"
                                    font.pixelSize: 10
                                    wrapMode: Text.WordWrap
                                    Layout.fillWidth: true
                                }

                                SettingsToggle {
                                    Layout.fillWidth: true
                                    text: "Auto-Save (while running and on exit)"
                                    checked: unifiedSettings.autoSaveOnExit
                                    onToggled: function(c) { unifiedSettings.settingChanged("autoSaveOnExit", c) }
                                }

                                // Save model button
                                // While the engine is loading (or failed to
                                // load) the button is dimmed and its label
                                // says why, rather than a live-looking button
                                // whose tap silently does nothing: a silent
                                // tap is indistinguishable from one that
                                // missed, so the user taps again.
                                Rectangle {
                                    objectName: "saveModelButton"
                                    Layout.fillWidth: true
                                    implicitHeight: 30
                                    radius: 5
                                    opacity: unifiedSettings.predictionsReady ? 1.0 : 0.45
                                    color: saveArea.containsMouse ? "#3a5a3a" : "#2a3a2a"
                                    border.color: "#4a6a4a"

                                    Text {
                                        objectName: "saveModelLabel"
                                        anchors.centerIn: parent
                                        text: unifiedSettings.predictionsReady
                                              ? "Save Now" : unifiedSettings.notReadyLabel
                                        color: "#aaffaa"
                                        font.pixelSize: 12
                                    }

                                    MouseArea {
                                        id: saveArea
                                        enabled: unifiedSettings.predictionsReady
                                        anchors.fill: parent
                                        hoverEnabled: true
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: { if (keyboard) keyboard.savePredictionModel() }
                                    }
                                }

                                // Clear user data button with multi-step confirmation
                                Rectangle {
                                    id: clearBtn
                                    objectName: "clearModelButton"
                                    Layout.fillWidth: true
                                    implicitHeight: 30
                                    radius: 5
                                    opacity: unifiedSettings.predictionsReady ? 1.0 : 0.45

                                    property int confirmStep: 0  // 0=idle, 1=first click, 2=cleared, 3=not all cleared

                                    color: {
                                        if (confirmStep === 2) return "#2a3a2a"
                                        if (confirmStep === 1) return clearArea.containsMouse ? "#7a2a2a" : "#5a2a2a"
                                        return clearArea.containsMouse ? "#5a2a2a" : "#3a2222"
                                    }
                                    border.color: confirmStep === 1 ? "#ff4444" : "#6a4444"
                                    border.width: confirmStep === 1 ? 2 : 1

                                    Text {
                                        objectName: "clearModelLabel"
                                        anchors.centerIn: parent
                                        text: {
                                            if (!unifiedSettings.predictionsReady) return unifiedSettings.notReadyLabel
                                            if (clearBtn.confirmStep === 3) return "Not all cleared. Try again."
                                            if (clearBtn.confirmStep === 2) return "Cleared!"
                                            if (clearBtn.confirmStep === 1) return "Are you sure? Click again to confirm"
                                            return "Clear Learned Data"
                                        }
                                        color: {
                                            if (clearBtn.confirmStep === 3) return "#ffcc66"
                                            if (clearBtn.confirmStep === 2) return "#aaffaa"
                                            if (clearBtn.confirmStep === 1) return "#ff6666"
                                            return "#ffaaaa"
                                        }
                                        font.pixelSize: 12
                                        font.bold: clearBtn.confirmStep === 1
                                    }

                                    Timer {
                                        id: clearResetTimer
                                        interval: 3000
                                        onTriggered: clearBtn.confirmStep = 0
                                    }

                                    MouseArea {
                                        id: clearArea
                                        enabled: unifiedSettings.predictionsReady
                                        anchors.fill: parent
                                        hoverEnabled: true
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: {
                                            if (clearBtn.confirmStep === 0) {
                                                clearBtn.confirmStep = 1
                                                clearResetTimer.restart()
                                            } else if (clearBtn.confirmStep === 1) {
                                                var cleared = keyboard ? keyboard.clearUserData() : false
                                                clearBtn.confirmStep = cleared ? 2 : 3
                                                clearResetTimer.restart()
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }

                    // ============================================================
                    // DATA & PRIVACY view -- privacy, updates, help, developer
                    // ============================================================
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 16
                        visible: unifiedSettings.currentView === "data"

                        // Standalone "Help & Shortcuts" button -- single
                        // entry, lifted out of the old "Tools" section.
                        Rectangle {
                            Layout.fillWidth: true
                            implicitHeight: 32
                            radius: 5
                            color: helpBtnArea.containsMouse ? "#3a3a5a" : "#2a2a3a"
                            border.color: "#4a4a6a"
                            border.width: 1

                            Text {
                                anchors.centerIn: parent
                                text: "Help & Shortcuts"
                                color: helpBtnArea.containsMouse ? "#cce" : "#aab"
                                font.pixelSize: 12
                            }

                            MouseArea {
                                id: helpBtnArea
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: unifiedSettings.showHelpRequested()
                            }
                        }

                        // -- Data Backup --
                        // Export the user's model + analytics + packs
                        // to a single .zip, import to restore on a new
                        // machine.  Telemetry anon_id is excluded by
                        // src/data_export.py -- contributions must not
                        // be linkable across machines.
                        SettingsSection {
                            title: "Data Backup"
                            Layout.fillWidth: true

                            ColumnLayout {
                                id: dataBackupCol
                                Layout.fillWidth: true
                                spacing: 6

                                property string statusMessage: ""
                                property string statusColor: "#aaffaa"
                                property string pendingImportPath: ""
                                property var pendingImportSummary: null

                                Text {
                                    text: "Back up your learned words, predictions, lifetime stats, and imported vocabulary packs to a single file. Move it to another computer to restore your data."
                                    color: "#aaa"
                                    font.pixelSize: 10
                                    wrapMode: Text.WordWrap
                                    Layout.fillWidth: true
                                }

                                Text {
                                    text: "Default folder: " + (keyboard ? keyboard.getDefaultExportDir() : "")
                                    color: "#777"
                                    font.pixelSize: 9
                                    wrapMode: Text.WrapAnywhere
                                    Layout.fillWidth: true
                                }

                                // Status / error toast
                                Text {
                                    text: dataBackupCol.statusMessage
                                    color: dataBackupCol.statusColor
                                    font.pixelSize: 11
                                    wrapMode: Text.WordWrap
                                    Layout.fillWidth: true
                                    visible: dataBackupCol.statusMessage !== ""
                                }

                                // Export button
                                Rectangle {
                                    Layout.fillWidth: true
                                    implicitHeight: 30
                                    radius: 5
                                    color: exportDataArea.containsMouse ? "#3a5a3a" : "#2a3a2a"
                                    border.color: "#4a6a4a"

                                    Text {
                                        anchors.centerIn: parent
                                        text: "Export Data…"
                                        color: "#aaffaa"
                                        font.pixelSize: 12
                                    }

                                    MouseArea {
                                        id: exportDataArea
                                        anchors.fill: parent
                                        hoverEnabled: true
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: {
                                            if (!keyboard) return
                                            // Native Save dialog opens via Python
                                            // QFileDialog so the suggested filename
                                            // pre-populates -- the QML labs dialog
                                            // ignores initial-filename hints on
                                            // some Qt versions.
                                            var path = keyboard.pickExportPath()
                                            if (path === "") return
                                            var err = keyboard.exportUserData(path)
                                            if (err === "") {
                                                dataBackupCol.statusMessage = "Exported to " + path
                                                dataBackupCol.statusColor = "#aaffaa"
                                            } else {
                                                dataBackupCol.statusMessage = "Export failed: " + err
                                                dataBackupCol.statusColor = "#ffaaaa"
                                            }
                                            dataBackupStatusTimer.restart()
                                        }
                                    }
                                }

                                // Import button
                                Rectangle {
                                    Layout.fillWidth: true
                                    implicitHeight: 30
                                    radius: 5
                                    color: importDataArea.containsMouse ? "#3a3a5a" : "#2a2a3a"
                                    border.color: "#4a4a6a"

                                    Text {
                                        anchors.centerIn: parent
                                        text: "Import Data…"
                                        color: "#aabbff"
                                        font.pixelSize: 12
                                    }

                                    MouseArea {
                                        id: importDataArea
                                        anchors.fill: parent
                                        hoverEnabled: true
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: {
                                            if (!keyboard) return
                                            var path = keyboard.pickImportPath()
                                            if (path === "") return
                                            var summary = keyboard.inspectUserExport(path)
                                            if (summary.ok) {
                                                dataBackupCol.pendingImportPath = path
                                                dataBackupCol.pendingImportSummary = summary
                                                dataBackupCol.statusMessage = ""
                                            } else {
                                                dataBackupCol.statusMessage = "Cannot use this file: " + summary.error
                                                dataBackupCol.statusColor = "#ffaaaa"
                                                dataBackupStatusTimer.restart()
                                            }
                                        }
                                    }
                                }

                                // Pending-import preview + confirm/cancel
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 4
                                    visible: dataBackupCol.pendingImportPath !== ""

                                    Rectangle {
                                        Layout.fillWidth: true
                                        radius: 5
                                        color: "#332a1a"
                                        border.color: "#aa6633"
                                        implicitHeight: importPreviewCol.implicitHeight + 12

                                        ColumnLayout {
                                            id: importPreviewCol
                                            anchors.left: parent.left
                                            anchors.right: parent.right
                                            anchors.verticalCenter: parent.verticalCenter
                                            anchors.leftMargin: 8
                                            anchors.rightMargin: 8
                                            spacing: 2

                                            Text {
                                                text: "About to replace your data"
                                                color: "#ffcc88"
                                                font.pixelSize: 11
                                                font.bold: true
                                            }
                                            Text {
                                                text: "Exported by Alpha-OSK v" + (dataBackupCol.pendingImportSummary ? dataBackupCol.pendingImportSummary.app_version : "")
                                                // app_version / exported_at come straight from the
                                                // imported archive's manifest.json -- a hand-crafted
                                                // backup file is untrusted input, same as pack.json.
                                                textFormat: Text.PlainText
                                                color: "#ccc"
                                                font.pixelSize: 10
                                            }
                                            Text {
                                                text: "Date: " + (dataBackupCol.pendingImportSummary ? dataBackupCol.pendingImportSummary.exported_at : "")
                                                textFormat: Text.PlainText
                                                color: "#ccc"
                                                font.pixelSize: 10
                                                Layout.fillWidth: true
                                                elide: Text.ElideRight
                                            }
                                            Text {
                                                text: (dataBackupCol.pendingImportSummary
                                                      ? dataBackupCol.pendingImportSummary.files.length + " files, "
                                                        + dataBackupCol.pendingImportSummary.pack_ids.length + " vocabulary packs"
                                                      : "")
                                                color: "#ccc"
                                                font.pixelSize: 10
                                            }
                                            Text {
                                                text: "Your current data will be saved to a rescue file in the exports folder before overwrite."
                                                color: "#999"
                                                font.pixelSize: 9
                                                wrapMode: Text.WordWrap
                                                Layout.fillWidth: true
                                            }
                                        }
                                    }

                                    RowLayout {
                                        Layout.fillWidth: true
                                        spacing: 6

                                        Rectangle {
                                            Layout.fillWidth: true
                                            implicitHeight: 28
                                            radius: 5
                                            color: applyImportArea.containsMouse ? "#5a3a3a" : "#3a2a2a"
                                            border.color: "#aa6666"
                                            Text {
                                                anchors.centerIn: parent
                                                text: "Replace My Data"
                                                color: "#ffcccc"
                                                font.pixelSize: 11
                                                font.bold: true
                                            }
                                            MouseArea {
                                                id: applyImportArea
                                                anchors.fill: parent
                                                hoverEnabled: true
                                                cursorShape: Qt.PointingHandCursor
                                                onClicked: {
                                                    if (!keyboard || dataBackupCol.pendingImportPath === "") return
                                                    var err = keyboard.importUserData(dataBackupCol.pendingImportPath)
                                                    if (err === "") {
                                                        dataBackupCol.statusMessage = "Imported. Re-enable vocabulary packs from Your Language Model if needed."
                                                        dataBackupCol.statusColor = "#aaffaa"
                                                    } else {
                                                        dataBackupCol.statusMessage = "Import failed: " + err
                                                        dataBackupCol.statusColor = "#ffaaaa"
                                                    }
                                                    dataBackupCol.pendingImportPath = ""
                                                    dataBackupCol.pendingImportSummary = null
                                                    dataBackupStatusTimer.restart()
                                                }
                                            }
                                        }

                                        Rectangle {
                                            Layout.preferredWidth: 80
                                            implicitHeight: 28
                                            radius: 5
                                            color: cancelImportArea.containsMouse ? "#3a3a3a" : "#2a2a2a"
                                            border.color: "#4a4a4a"
                                            Text {
                                                anchors.centerIn: parent
                                                text: "Cancel"
                                                color: "#aaa"
                                                font.pixelSize: 11
                                            }
                                            MouseArea {
                                                id: cancelImportArea
                                                anchors.fill: parent
                                                hoverEnabled: true
                                                cursorShape: Qt.PointingHandCursor
                                                onClicked: {
                                                    dataBackupCol.pendingImportPath = ""
                                                    dataBackupCol.pendingImportSummary = null
                                                    dataBackupCol.statusMessage = ""
                                                }
                                            }
                                        }
                                    }
                                }

                                Timer {
                                    id: dataBackupStatusTimer
                                    interval: 6000
                                    onTriggered: dataBackupCol.statusMessage = ""
                                }
                            }
                        }

                        // -- Privacy --
                        // Opt-in usage telemetry. OFF by default. The
                        // toggle's persisted state lives in the
                        // TelemetryClient's own JSON file (telemetry.json),
                        // not in appSettings, because the bridge owns the
                        // anon_id lifecycle and we want a single source of
                        // truth. See docs/PRIVACY.md (user-facing) and
                        // docs/architecture/TELEMETRY.md (design).
                        SettingsSection {
                            title: "Privacy"
                            Layout.fillWidth: true

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 6

                                Text {
                                    text: "Alpha-OSK runs entirely on your computer. Nothing leaves your machine unless you opt in below."
                                    color: "#aaa"
                                    font.pixelSize: 10
                                    wrapMode: Text.WordWrap
                                    Layout.fillWidth: true
                                }

                                // Low-key heads-up, not a dialog: password-field
                                // auto-detect fails open (see password_detect.py),
                                // so when it has no working backend this session,
                                // the title-bar Learning switch is the only thing
                                // stopping a password from reaching the model.
                                Text {
                                    visible: !unifiedSettings.passwordDetectionAvailable
                                    text: "Password-field auto-detection is unavailable this session (see the app log). Use the Learning switch in the title bar before typing a password."
                                    color: "#e0a85a"
                                    font.pixelSize: 10
                                    wrapMode: Text.WordWrap
                                    Layout.fillWidth: true
                                }

                                // Lives under Privacy rather than Smart
                                // Typing because the question it raises is
                                // "may the keyboard notice personal details
                                // you type", not "how should typing behave".
                                // Detection is local-only and never runs in
                                // privacy mode; nothing is stored until the
                                // user taps Save on the offer.
                                SettingsToggle {
                                    Layout.fillWidth: true
                                    text: "Offer to save emails, phones and addresses"
                                    description: "Spots them as you type and offers a one-tap save to Snippets"
                                    checked: unifiedSettings.snippetDetection
                                    onToggled: function(c) { unifiedSettings.settingChanged("snippetDetection", c) }
                                }

                                SettingsToggle {
                                    id: telemetryToggle
                                    Layout.fillWidth: true
                                    text: "Share anonymous usage stats"
                                    // Initial state queried once on mount.
                                    // No appSettings binding -- the
                                    // TelemetryClient is authoritative.
                                    checked: false
                                    Component.onCompleted: {
                                        if (telemetry) checked = telemetry.getEnabled()
                                    }
                                    onToggled: function(c) {
                                        if (telemetry) telemetry.setEnabled(c)
                                    }
                                }

                                Text {
                                    text: "Sends a small weekly report (lifetime keystroke totals only) so we can track total community impact. No content, no words, no per-key data. Off by default. See docs/PRIVACY.md for the full list."
                                    color: "#888"
                                    font.pixelSize: 9
                                    wrapMode: Text.WordWrap
                                    Layout.fillWidth: true
                                    visible: telemetryToggle.checked
                                }

                                // Right-to-be-forgotten button. Only shown
                                // when the toggle is on, since there's no
                                // contributed row to delete otherwise.
                                // Two-step confirmation matches the
                                // "Clear Learned Data" button's pattern.
                                Rectangle {
                                    id: forgetBtn
                                    Layout.fillWidth: true
                                    implicitHeight: 30
                                    radius: 5
                                    visible: telemetryToggle.checked

                                    property int confirmStep: 0  // 0=idle, 1=first click, 2=confirmed

                                    color: {
                                        if (confirmStep === 2) return "#2a3a2a"
                                        if (confirmStep === 1) return forgetArea.containsMouse ? "#7a2a2a" : "#5a2a2a"
                                        return forgetArea.containsMouse ? "#3a3a3a" : "#2a2a2a"
                                    }
                                    border.color: confirmStep === 1 ? "#ff4444" : "#4a4a4a"
                                    border.width: confirmStep === 1 ? 2 : 1

                                    Text {
                                        anchors.centerIn: parent
                                        text: {
                                            if (forgetBtn.confirmStep === 2) return "Deleted!"
                                            if (forgetBtn.confirmStep === 1) return "Click again to confirm"
                                            return "Delete my contributed data"
                                        }
                                        color: {
                                            if (forgetBtn.confirmStep === 2) return "#aaffaa"
                                            if (forgetBtn.confirmStep === 1) return "#ff6666"
                                            return "#ccc"
                                        }
                                        font.pixelSize: 11
                                        font.bold: forgetBtn.confirmStep === 1
                                    }

                                    Timer {
                                        id: forgetResetTimer
                                        interval: 3000
                                        onTriggered: forgetBtn.confirmStep = 0
                                    }

                                    MouseArea {
                                        id: forgetArea
                                        anchors.fill: parent
                                        hoverEnabled: true
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: {
                                            if (forgetBtn.confirmStep === 0) {
                                                forgetBtn.confirmStep = 1
                                                forgetResetTimer.restart()
                                            } else if (forgetBtn.confirmStep === 1) {
                                                if (telemetry) telemetry.forgetData()
                                                forgetBtn.confirmStep = 2
                                                forgetResetTimer.restart()
                                            }
                                        }
                                    }
                                }
                            }
                        }

                        // Research study: a quiet way in for someone who was
                        // invited to take part, not a headline feature -- a
                        // single low-key row rather than its own section,
                        // parked beside Privacy because it is the same kind
                        // of question ("what happens with my data").
                        Rectangle {
                            Layout.fillWidth: true
                            implicitHeight: 30
                            radius: 5
                            color: studyBtnArea.containsMouse ? "#3a3a3a" : "#2a2a2a"
                            border.color: "#4a4a4a"
                            border.width: 1

                            Text {
                                anchors.centerIn: parent
                                text: "Research Study"
                                color: studyBtnArea.containsMouse ? "#ccc" : "#999"
                                font.pixelSize: 11
                            }

                            MouseArea {
                                id: studyBtnArea
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: unifiedSettings.showStudyRequested()
                            }
                        }

                        // -- Updates --
                        SettingsSection {
                            title: "Updates"
                            Layout.fillWidth: true

                            // Running version -- read straight from the bridge
                            // (src/__version__.py).  First place to look when
                            // diagnosing "did the auto-update actually apply?"
                            Text {
                                Layout.fillWidth: true
                                color: "#bbb"
                                font.pixelSize: 12
                                text: unifiedSettings.appVersion !== ""
                                      ? "Installed: Alpha-OSK v" + unifiedSettings.appVersion
                                      : ""
                                visible: unifiedSettings.appVersion !== ""
                            }

                            SettingsToggle {
                                Layout.fillWidth: true
                                text: "Check for updates on startup"
                                checked: unifiedSettings.autoCheckUpdates
                                onToggled: function(c) { unifiedSettings.settingChanged("autoCheckUpdates", c) }
                            }

                            // "Check now" row -- kicks the bridge and shows
                            // status text returned via the updateStatus
                            // property (the parent wires this to update
                            // signals from the bridge).
                            Item {
                                Layout.fillWidth: true
                                implicitHeight: 32

                                RowLayout {
                                    anchors.fill: parent
                                    spacing: 8

                                    Button {
                                        text: "Check Now"
                                        enabled: unifiedSettings.updateStatus !== "checking"
                                        onClicked: unifiedSettings.checkForUpdatesNowRequested()
                                    }
                                    Text {
                                        Layout.fillWidth: true
                                        color: "#bbb"
                                        font.pixelSize: 12
                                        elide: Text.ElideRight
                                        text: {
                                            switch (unifiedSettings.updateStatus) {
                                                case "checking": return "Checking…"
                                                case "uptodate": return "Up to date."
                                                case "available": return "Update available -- see banner."
                                                case "failed":   return "Check failed -- try again later."
                                                default: return ""
                                            }
                                        }
                                    }
                                }
                            }
                        }

                        // -- Diagnostics --
                        // The log is the only artefact a user can hand
                        // over when something goes wrong: the frozen
                        // build has no console, so a crash leaves no
                        // other trace.  Its path used to be announced
                        // only *inside* the log itself at startup, which
                        // is no help to anyone who cannot already find
                        // it, so the two buttons below are the whole
                        // point of this section.
                        SettingsSection {
                            title: "Diagnostics"
                            Layout.fillWidth: true

                            ColumnLayout {
                                id: diagnosticsCol
                                Layout.fillWidth: true
                                spacing: 6

                                // Read once: the path is fixed for the
                                // life of the process.
                                property string logPath: keyboard ? keyboard.getLogPath() : ""
                                property string statusMessage: ""

                                Text {
                                    Layout.fillWidth: true
                                    text: "Alpha-OSK writes errors and crashes to a log file on this computer. It records what went wrong, never what you type. Attach it when you report a bug."
                                    textFormat: Text.PlainText
                                    color: "#aaa"
                                    font.pixelSize: 10
                                    wrapMode: Text.WordWrap
                                }

                                Text {
                                    Layout.fillWidth: true
                                    visible: diagnosticsCol.logPath !== ""
                                    text: diagnosticsCol.logPath
                                    textFormat: Text.PlainText
                                    color: "#888"
                                    font.pixelSize: 10
                                    elide: Text.ElideMiddle
                                }

                                // Rectangle + MouseArea rather than a
                                // Controls Button, matching the Data
                                // Backup buttons directly above: a
                                // full-width 30 px target is what this
                                // keyboard's own accessibility rule asks
                                // for, and the default control is neither
                                // full width nor themed.  Neutral greys,
                                // not Export's green or Import's blue,
                                // because nothing here moves data.
                                Rectangle {
                                    Layout.fillWidth: true
                                    Layout.topMargin: 2
                                    visible: diagnosticsCol.logPath !== ""
                                    implicitHeight: 30
                                    radius: 5
                                    color: openLogArea.containsMouse ? "#3a3a3a" : "#2a2a2a"
                                    border.color: "#4a4a4a"

                                    Text {
                                        anchors.centerIn: parent
                                        text: "Open Log Folder"
                                        textFormat: Text.PlainText
                                        color: "#dddddd"
                                        font.pixelSize: 12
                                    }

                                    MouseArea {
                                        id: openLogArea
                                        anchors.fill: parent
                                        hoverEnabled: true
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: {
                                            var ok = keyboard ? keyboard.openLogFolder() : false
                                            // Silent on success: the folder
                                            // opening is its own feedback.
                                            diagnosticsCol.statusMessage = ok
                                                ? ""
                                                : "Could not open the folder. Copy the path instead."
                                            diagnosticsStatusTimer.restart()
                                        }
                                    }
                                }

                                // The fallback for a session with no file
                                // manager (remote desktop), and for
                                // pasting the path into a bug report.
                                Rectangle {
                                    Layout.fillWidth: true
                                    visible: diagnosticsCol.logPath !== ""
                                    implicitHeight: 30
                                    radius: 5
                                    color: copyLogArea.containsMouse ? "#3a3a3a" : "#2a2a2a"
                                    border.color: "#4a4a4a"

                                    Text {
                                        anchors.centerIn: parent
                                        text: "Copy Path"
                                        textFormat: Text.PlainText
                                        color: "#dddddd"
                                        font.pixelSize: 12
                                    }

                                    MouseArea {
                                        id: copyLogArea
                                        anchors.fill: parent
                                        hoverEnabled: true
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: {
                                            var ok = keyboard ? keyboard.copyLogPath() : false
                                            // A clipboard write is invisible,
                                            // so both outcomes have to say so.
                                            diagnosticsCol.statusMessage = ok
                                                ? "Path copied."
                                                : "Could not copy the path."
                                            diagnosticsStatusTimer.restart()
                                        }
                                    }
                                }

                                Text {
                                    Layout.fillWidth: true
                                    visible: diagnosticsCol.statusMessage !== ""
                                    text: diagnosticsCol.statusMessage
                                    textFormat: Text.PlainText
                                    color: "#bbbbbb"
                                    font.pixelSize: 11
                                    wrapMode: Text.WordWrap
                                }

                                Timer {
                                    id: diagnosticsStatusTimer
                                    interval: 3000
                                    onTriggered: diagnosticsCol.statusMessage = ""
                                }
                            }
                        }

                        // -- Developer --
                        SettingsSection {
                            title: "Developer"
                            Layout.fillWidth: true

                            SettingsToggle {
                                Layout.fillWidth: true
                                text: "Debug Mode"
                                checked: unifiedSettings.debugMode
                                onToggled: function(c) { unifiedSettings.settingChanged("debugMode", c) }
                            }
                        }
                    }

                    // ============================================================
                    // FUNCTION KEYS view -- show the rows, and program a key
                    //
                    // This page is the **left-click route into the key
                    // editor**, and it replaced one: the rows used to carry
                    // an Edit toggle that put every key into "tap to
                    // program".  Right-click is unreachable for a
                    // dwell-click, switch-access, head- or eye-tracker
                    // pointer and for a single-button adaptive mouse, so a
                    // second route is not optional.  A list beats a mode on
                    // every count that matters here: the rows are far bigger
                    // targets than a 36 px keycap, there is no mode to get
                    // stuck in, and it is the only surface that shows an
                    // assignment the user has forgotten making.  It also
                    // gave the rows their thirteenth key back.
                    // ============================================================
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 16
                        visible: unifiedSettings.currentView === "fkeys"

                        SettingsSection {
                            title: "Show"
                            Layout.fillWidth: true

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 6

                                SettingsToggle {
                                    Layout.fillWidth: true
                                    text: "Function Keys (F1–F12)"
                                    checked: unifiedSettings.showFunctionRow
                                    onToggled: function(c) { unifiedSettings.settingChanged("functionRow", c) }
                                }

                                // Its own toggle rather than a second line
                                // inside the row above: these twelve are the
                                // macro keys, and someone who wants only
                                // those should not have to spend the height
                                // of the standard row to get them.
                                SettingsToggle {
                                    Layout.fillWidth: true
                                    text: "Extra Function Keys (F13–F24)"
                                    checked: unifiedSettings.showExtraFunctionRow
                                    onToggled: function(c) { unifiedSettings.settingChanged("extraFunctionRow", c) }
                                }
                            }
                        }

                        // F13-F24 first, ahead of the numerically earlier
                        // keys, because these are the ones the feature is
                        // for: nothing binds them, so they are the ones a
                        // user comes here to program.  Putting F1-F12 first
                        // would mean scrolling past twelve keys nobody
                        // should reassign, every visit.
                        SettingsSection {
                            title: "F13–F24 · free to assign"
                            Layout.fillWidth: true

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 6

                                Text {
                                    Layout.fillWidth: true
                                    text: "Nothing binds these by default, so giving one a job "
                                        + "cannot collide with a shortcut you already use."
                                    textFormat: Text.PlainText
                                    color: "#888"
                                    font.pixelSize: 10
                                    wrapMode: Text.WordWrap
                                }

                                Repeater {
                                    model: unifiedSettings.keyRowsFor(true)
                                    delegate: keyActionRowDelegate
                                }
                            }
                        }

                        SettingsSection {
                            title: "F1–F12 · already bound in most apps"
                            Layout.fillWidth: true

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 6

                                Text {
                                    Layout.fillWidth: true
                                    text: "Most programs already use these. Reassigning F5 costs "
                                        + "you refresh everywhere, so prefer F13–F24 where you can."
                                    textFormat: Text.PlainText
                                    color: "#888"
                                    font.pixelSize: 10
                                    wrapMode: Text.WordWrap
                                }

                                Repeater {
                                    model: unifiedSettings.keyRowsFor(false)
                                    delegate: keyActionRowDelegate
                                }
                            }
                        }
                    }

                    // ============================================================
                    // DICTATION view -- voice input, transcription service, mic
                    // ============================================================
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 16
                        visible: unifiedSettings.currentView === "dictation"

                        // -- Voice Input --
                        SettingsSection {
                            title: "Voice Input"
                            Layout.fillWidth: true

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 4

                                SettingsToggle {
                                    Layout.fillWidth: true
                                    text: "Enable Dictation"
                                    description: unifiedSettings.dictationAvailable
                                               ? "Click the microphone in the suggestion bar to speak"
                                               : "Audio input is not available on this system"
                                    enabled: unifiedSettings.dictationAvailable
                                    checked: unifiedSettings.dictationEnabled
                                    onToggled: function(c) { unifiedSettings.settingChanged("dictationEnabled", c) }
                                }

                                SettingsToggle {
                                    objectName: "dictationTypeIntoAppToggle"
                                    Layout.fillWidth: true
                                    text: "Type Into the App"
                                    description: "Off: the words only show in the bar, go to the clipboard and History"
                                    enabled: unifiedSettings.dictationEnabled
                                    checked: unifiedSettings.dictationTypeIntoApp
                                    onToggled: function(c) { unifiedSettings.settingChanged("dictationTypeIntoApp", c) }
                                }

                                SettingsToggle {
                                    Layout.fillWidth: true
                                    text: "Type As You Speak"
                                    description: "Insert each phrase as it is recognised, instead of all at once when you stop"
                                    enabled: unifiedSettings.dictationEnabled && unifiedSettings.dictationTypeIntoApp
                                    checked: unifiedSettings.dictationStreamInserts
                                    onToggled: function(c) { unifiedSettings.settingChanged("dictationStreamInserts", c) }
                                }

                                SettingsToggle {
                                    objectName: "dictationAutoCopyToggle"
                                    Layout.fillWidth: true
                                    text: "Copy Finished Dictation"
                                    description: "Put each finished dictation on the clipboard. Windows clipboard history may keep it"
                                    enabled: unifiedSettings.dictationEnabled
                                    checked: unifiedSettings.dictationAutoCopy
                                    onToggled: function(c) { unifiedSettings.settingChanged("dictationAutoCopy", c) }
                                }
                            }
                        }

                        // -- Transcription Service --
                        // Deepgram-backed.  The key is entered here rather than
                        // in a config file so a non-technical user never has to
                        // touch one; it's stored by the bridge, not appSettings
                        // (same reasoning as the telemetry anon_id: this file
                        // only ever sees a masked form of an already-saved key).
                        SettingsSection {
                            title: "Transcription Service"
                            Layout.fillWidth: true

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 8

                                Text {
                                    Layout.fillWidth: true
                                    text: "Dictation uses Deepgram. Audio is streamed to their service while the microphone is on; nothing is sent at any other time. Get a key at console.deepgram.com."
                                    textFormat: Text.PlainText
                                    color: "#888"
                                    font.pixelSize: 10
                                    wrapMode: Text.WordWrap
                                }

                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 6

                                    TextField {
                                        id: dictationKeyField
                                        objectName: "dictationKeyField"
                                        Layout.fillWidth: true
                                        Layout.preferredHeight: 32
                                        echoMode: TextInput.Password
                                        selectByMouse: true
                                        color: "#f0f0f0"
                                        font.pixelSize: 13
                                        selectionColor: "#4a9eff"
                                        selectedTextColor: "#fff"
                                        leftPadding: 10
                                        rightPadding: 10
                                        verticalAlignment: Text.AlignVCenter
                                        placeholderText: unifiedSettings.dictationHasKey
                                                       ? unifiedSettings.dictationMaskedKey
                                                       : "Paste your Deepgram API key"

                                        // This window can't hold OS focus (WS_EX_NOACTIVATE /
                                        // WindowDoesNotAcceptFocus), so the OSK's own keys can't
                                        // type into this field. The Paste button below is the
                                        // route for a user who cannot use a physical keyboard.
                                        background: Rectangle {
                                            color: "#1a1a2a"
                                            radius: 6
                                            border.color: dictationKeyField.activeFocus ? "#4a9eff" : "#444"
                                            border.width: 1
                                        }
                                    }
                                }

                                // Large, labelled targets.  Paste matters most: this
                                // window cannot take OS focus, so the OSK's own keys
                                // cannot type into the field above.
                                Flow {
                                    Layout.fillWidth: true
                                    spacing: 6

                                    SettingsButton {
                                        objectName: "dictationKeyPasteButton"
                                        text: "Paste and Save"
                                        tone: "go"
                                        onClicked: {
                                            // paste() inserts at the caret, so a key already
                                            // in the field (Ctrl+V, or a second tap) would be
                                            // saved twice over.  The button means "replace".
                                            dictationKeyField.text = ""
                                            dictationKeyField.paste()
                                            unifiedSettings.settingChanged("dictationApiKey", dictationKeyField.text)
                                            dictationKeyField.text = ""
                                        }
                                    }
                                    SettingsButton {
                                        text: "Save"
                                        onClicked: {
                                            unifiedSettings.settingChanged("dictationApiKey", dictationKeyField.text)
                                            dictationKeyField.text = ""
                                        }
                                    }
                                    SettingsButton {
                                        text: "Clear"
                                        onClicked: unifiedSettings.settingChanged("dictationApiKeyCleared", true)
                                    }
                                }

                                // -- Model picker --
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 4
                                    Layout.topMargin: 4

                                    Text {
                                        text: "Model"
                                        textFormat: Text.PlainText
                                        color: "#c0c0c0"
                                        font.pixelSize: 12
                                    }

                                    Text {
                                        Layout.fillWidth: true
                                        visible: unifiedSettings.dictationModels.length === 0
                                        text: "No transcription models available."
                                        textFormat: Text.PlainText
                                        color: "#888"
                                        font.pixelSize: 10
                                        wrapMode: Text.WordWrap
                                    }

                                    // Flow, not Row, and Layout.fillWidth is the
                                    // load-bearing half. A Row sizes to its content,
                                    // and in a ColumnLayout that raises the whole
                                    // column's implicit width, so these two long model
                                    // labels ("Nova 3, most accurate, best for
                                    // dictation") made every fillWidth sibling size to
                                    // a width the 360 px window does not have: the
                                    // Deepgram paragraph wrapped past the right edge
                                    // and the language chips were clipped mid-word.
                                    // One overflowing child clips the whole category.
                                    Flow {
                                        Layout.fillWidth: true
                                        spacing: 6
                                        visible: unifiedSettings.dictationModels.length > 0

                                        Repeater {
                                            model: unifiedSettings.dictationModels

                                            Rectangle {
                                                id: modelPill
                                                // Flow wraps *between* chips but cannot shrink one:
                                                // a single label wider than the window still overhangs
                                                // it, which is the other half of the same bug. The cap
                                                // is read off flickArea (sized by the window, never by
                                                // its content) so there is no child-to-parent loop.
                                                readonly property real maxTextW:
                                                    flickArea.width - 34 - 12 - 28 - 20
                                                implicitWidth: modelPillText.width + 20
                                                height: 28
                                                radius: 5
                                                property bool isCurrent: unifiedSettings.dictationModel === modelData.id
                                                color: modelPill.isCurrent
                                                       ? "#4a9eff" : (modelPillArea.containsMouse ? "#444" : "#333")
                                                border.color: modelPill.isCurrent ? "#6ab4ff" : "#555"

                                                Text {
                                                    id: modelPillText
                                                    anchors.centerIn: parent
                                                    width: Math.min(implicitWidth, modelPill.maxTextW)
                                                    elide: Text.ElideRight
                                                    text: modelData.label
                                                    textFormat: Text.PlainText
                                                    color: modelPill.isCurrent ? "#fff" : "#ccc"
                                                    font.pixelSize: 11
                                                    font.weight: Font.DemiBold
                                                }

                                                MouseArea {
                                                    id: modelPillArea
                                                    anchors.fill: parent
                                                    hoverEnabled: true
                                                    cursorShape: Qt.PointingHandCursor
                                                    onClicked: unifiedSettings.settingChanged("dictationModel", modelData.id)
                                                }
                                            }
                                        }
                                    }
                                }

                                // -- Language picker --
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 4
                                    Layout.topMargin: 4

                                    Text {
                                        text: "Language"
                                        textFormat: Text.PlainText
                                        color: "#c0c0c0"
                                        font.pixelSize: 12
                                    }

                                    Flow {
                                        Layout.fillWidth: true
                                        spacing: 6

                                        Repeater {
                                            model: unifiedSettings.dictationLanguages

                                            Rectangle {
                                                id: langPill
                                                // Same cap as the model chip above, same reason.
                                                readonly property real maxTextW:
                                                    flickArea.width - 34 - 12 - 28 - 20
                                                implicitWidth: langPillText.width + 20
                                                height: 28
                                                radius: 5
                                                property bool isCurrent: unifiedSettings.dictationLanguage === modelData.id
                                                color: langPill.isCurrent
                                                       ? "#4a9eff" : (langPillArea.containsMouse ? "#444" : "#333")
                                                border.color: langPill.isCurrent ? "#6ab4ff" : "#555"

                                                Text {
                                                    id: langPillText
                                                    anchors.centerIn: parent
                                                    width: Math.min(implicitWidth, langPill.maxTextW)
                                                    elide: Text.ElideRight
                                                    text: modelData.label
                                                    textFormat: Text.PlainText
                                                    color: langPill.isCurrent ? "#fff" : "#ccc"
                                                    font.pixelSize: 11
                                                    font.weight: Font.DemiBold
                                                }

                                                MouseArea {
                                                    id: langPillArea
                                                    anchors.fill: parent
                                                    hoverEnabled: true
                                                    cursorShape: Qt.PointingHandCursor
                                                    onClicked: unifiedSettings.settingChanged("dictationLanguage", modelData.id)
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }

                        // -- Microphone --
                        // Long device names rule out a pill row (the layout /
                        // model pills above), so this reuses the compat-mode
                        // card shape instead: one full-width row per device,
                        // elided rather than wrapped since a driver name can
                        // run well past what two lines would still make readable.
                        SettingsSection {
                            title: "Microphone"
                            Layout.fillWidth: true

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 4

                                Repeater {
                                    model: [{ id: "", label: "System default" }].concat(
                                        unifiedSettings.dictationDevices.map(function(d) { return { id: d, label: d } })
                                    )

                                    Rectangle {
                                        id: devCard
                                        Layout.fillWidth: true
                                        implicitHeight: 30
                                        radius: 5
                                        property bool isCurrent: unifiedSettings.dictationDevice === modelData.id
                                        color: devCard.isCurrent
                                               ? "#2d4a7a" : (devArea.containsMouse ? "#3a3a3a" : "#2a2a2a")
                                        border.color: devCard.isCurrent ? "#6ab4ff" : "#444"
                                        border.width: devCard.isCurrent ? 2 : 1

                                        Text {
                                            anchors.left: parent.left
                                            anchors.right: parent.right
                                            anchors.verticalCenter: parent.verticalCenter
                                            anchors.leftMargin: 10
                                            anchors.rightMargin: 10
                                            text: modelData.label
                                            textFormat: Text.PlainText
                                            color: devCard.isCurrent ? "#fff" : "#ccc"
                                            font.pixelSize: 11
                                            elide: Text.ElideRight
                                        }

                                        MouseArea {
                                            id: devArea
                                            anchors.fill: parent
                                            hoverEnabled: true
                                            cursorShape: Qt.PointingHandCursor
                                            onClicked: unifiedSettings.settingChanged("dictationDevice", modelData.id)
                                        }
                                    }
                                }
                            }
                        }

                        // -- Stop Listening --
                        SettingsSection {
                            title: "Stop Listening"
                            Layout.fillWidth: true

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 10

                                // Silence timeout -- 0 disables the auto-stop
                                // entirely, so the label reads "Off" rather
                                // than a confusing "0s".
                                Item {
                                    Layout.fillWidth: true
                                    implicitHeight: 28

                                    RowLayout {
                                        anchors.fill: parent
                                        anchors.leftMargin: 4
                                        anchors.rightMargin: 4
                                        spacing: 8

                                        Text {
                                            text: "Stop after silence"
                                            textFormat: Text.PlainText
                                            color: "#c0c0c0"
                                            font.pixelSize: 12
                                        }

                                        Slider {
                                            id: silenceSlider
                                            Layout.fillWidth: true
                                            from: 0
                                            to: 30
                                            stepSize: 1
                                            value: unifiedSettings.dictationSilenceSeconds

                                            background: Rectangle {
                                                x: silenceSlider.leftPadding
                                                y: silenceSlider.topPadding + silenceSlider.availableHeight / 2 - height / 2
                                                width: silenceSlider.availableWidth
                                                height: 4
                                                radius: 2
                                                color: "#333"

                                                Rectangle {
                                                    width: silenceSlider.visualPosition * parent.width
                                                    height: parent.height
                                                    radius: 2
                                                    color: "#4a9eff"
                                                }
                                            }

                                            handle: Rectangle {
                                                x: silenceSlider.leftPadding + silenceSlider.visualPosition * (silenceSlider.availableWidth - width)
                                                y: silenceSlider.topPadding + silenceSlider.availableHeight / 2 - height / 2
                                                width: 14
                                                height: 14
                                                radius: 7
                                                color: silenceSlider.pressed ? "#fff" : "#ddd"
                                            }

                                            onMoved: unifiedSettings.settingChanged("dictationSilenceSeconds", value)
                                        }

                                        Text {
                                            text: silenceSlider.value === 0 ? "Off" : silenceSlider.value + "s"
                                            textFormat: Text.PlainText
                                            color: "#fff"
                                            font.pixelSize: 11
                                            Layout.preferredWidth: 32
                                            horizontalAlignment: Text.AlignRight
                                        }
                                    }
                                }

                                // Maximum length -- hard cap on one utterance,
                                // independent of the silence timeout above.
                                Item {
                                    Layout.fillWidth: true
                                    implicitHeight: 28

                                    RowLayout {
                                        anchors.fill: parent
                                        anchors.leftMargin: 4
                                        anchors.rightMargin: 4
                                        spacing: 8

                                        Text {
                                            text: "Maximum length"
                                            textFormat: Text.PlainText
                                            color: "#c0c0c0"
                                            font.pixelSize: 12
                                        }

                                        Slider {
                                            id: maxLenSlider
                                            Layout.fillWidth: true
                                            from: 15
                                            to: 600
                                            stepSize: 15
                                            value: unifiedSettings.dictationMaxSeconds

                                            background: Rectangle {
                                                x: maxLenSlider.leftPadding
                                                y: maxLenSlider.topPadding + maxLenSlider.availableHeight / 2 - height / 2
                                                width: maxLenSlider.availableWidth
                                                height: 4
                                                radius: 2
                                                color: "#333"

                                                Rectangle {
                                                    width: maxLenSlider.visualPosition * parent.width
                                                    height: parent.height
                                                    radius: 2
                                                    color: "#4a9eff"
                                                }
                                            }

                                            handle: Rectangle {
                                                x: maxLenSlider.leftPadding + maxLenSlider.visualPosition * (maxLenSlider.availableWidth - width)
                                                y: maxLenSlider.topPadding + maxLenSlider.availableHeight / 2 - height / 2
                                                width: 14
                                                height: 14
                                                radius: 7
                                                color: maxLenSlider.pressed ? "#fff" : "#ddd"
                                            }

                                            onMoved: unifiedSettings.settingChanged("dictationMaxSeconds", value)
                                        }

                                        Text {
                                            text: {
                                                var v = maxLenSlider.value
                                                if (v < 60) return v + "s"
                                                var m = Math.floor(v / 60)
                                                var s = v % 60
                                                return s === 0 ? (m + "m") : (m + "m " + s + "s")
                                            }
                                            textFormat: Text.PlainText
                                            color: "#fff"
                                            font.pixelSize: 11
                                            Layout.preferredWidth: 46
                                            horizontalAlignment: Text.AlignRight
                                        }
                                    }
                                }
                            }
                        }

                        // -- Custom Words --
                        SettingsSection {
                            title: "Custom Words"
                            Layout.fillWidth: true

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 6

                                Text {
                                    Layout.fillWidth: true
                                    text: "Names, jargon and acronyms to listen for, one per line."
                                    textFormat: Text.PlainText
                                    color: "#888"
                                    font.pixelSize: 10
                                    wrapMode: Text.WordWrap
                                }

                                ScrollView {
                                    Layout.fillWidth: true
                                    Layout.preferredHeight: 100
                                    clip: true

                                    TextArea {
                                        id: dictationKeytermsField
                                        text: unifiedSettings.dictationKeyterms
                                        wrapMode: TextArea.Wrap
                                        selectByMouse: true
                                        color: "#f0f0f0"
                                        font.pixelSize: 12
                                        selectionColor: "#4a9eff"
                                        selectedTextColor: "#fff"
                                        leftPadding: 8
                                        rightPadding: 8
                                        topPadding: 6
                                        bottomPadding: 6

                                        background: Rectangle {
                                            color: "#1a1a2a"
                                            radius: 6
                                            border.color: dictationKeytermsField.activeFocus ? "#4a9eff" : "#444"
                                            border.width: 1
                                        }
                                    }
                                }

                                Rectangle {
                                    Layout.fillWidth: true
                                    implicitHeight: 30
                                    radius: 5
                                    color: dictKeytermsSaveArea.containsMouse ? "#3a5a3a" : "#2a3a2a"
                                    border.color: "#4a6a4a"

                                    Text {
                                        anchors.centerIn: parent
                                        text: "Save"
                                        textFormat: Text.PlainText
                                        color: "#aaffaa"
                                        font.pixelSize: 12
                                    }

                                    MouseArea {
                                        id: dictKeytermsSaveArea
                                        anchors.fill: parent
                                        hoverEnabled: true
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: unifiedSettings.settingChanged("dictationKeyterms", dictationKeytermsField.text)
                                    }
                                }
                            }
                        }

                        // -- AI Cleanup --
                        SettingsSection {
                            title: "AI Cleanup"
                            Layout.fillWidth: true

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 8

                                Text {
                                    Layout.fillWidth: true
                                    text: "Sends the transcript to Anthropic using your key. Used for AI cleanup and for Write with AI below; nothing is sent unless one of them is on."
                                    textFormat: Text.PlainText
                                    color: "#888"
                                    font.pixelSize: 10
                                    wrapMode: Text.WordWrap
                                }

                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 6

                                    TextField {
                                        id: anthropicKeyField
                                        objectName: "anthropicKeyField"
                                        Layout.fillWidth: true
                                        Layout.preferredHeight: 32
                                        echoMode: TextInput.Password
                                        selectByMouse: true
                                        color: "#f0f0f0"
                                        font.pixelSize: 13
                                        selectionColor: "#4a9eff"
                                        selectedTextColor: "#fff"
                                        leftPadding: 10
                                        rightPadding: 10
                                        verticalAlignment: Text.AlignVCenter
                                        placeholderText: unifiedSettings.dictationHasAnthropicKey
                                                       ? unifiedSettings.dictationMaskedAnthropicKey
                                                       : "Paste your Anthropic API key"
                                        background: Rectangle {
                                            color: "#1a1a2a"
                                            radius: 6
                                            border.color: anthropicKeyField.activeFocus ? "#4a9eff" : "#444"
                                            border.width: 1
                                        }
                                    }
                                }

                                Flow {
                                    Layout.fillWidth: true
                                    spacing: 6

                                    SettingsButton {
                                        objectName: "anthropicKeyPasteButton"
                                        text: "Paste and Save"
                                        tone: "go"
                                        onClicked: {
                                            // paste() inserts at the caret, so a key already
                                            // in the field (Ctrl+V, or a second tap) would be
                                            // saved twice over.  The button means "replace".
                                            anthropicKeyField.text = ""
                                            anthropicKeyField.paste()
                                            unifiedSettings.settingChanged("dictationAnthropicKey", anthropicKeyField.text)
                                            anthropicKeyField.text = ""
                                        }
                                    }
                                    SettingsButton {
                                        text: "Save"
                                        onClicked: {
                                            unifiedSettings.settingChanged("dictationAnthropicKey", anthropicKeyField.text)
                                            anthropicKeyField.text = ""
                                        }
                                    }
                                    SettingsButton {
                                        text: "Clear"
                                        onClicked: unifiedSettings.settingChanged("dictationAnthropicKeyCleared", true)
                                    }
                                }

                                SettingsToggle {
                                    objectName: "dictationCleanupToggle"
                                    Layout.fillWidth: true
                                    text: "Clean up with AI"
                                    description: unifiedSettings.dictationHasAnthropicKey
                                               ? "Fix punctuation and slips in what you said before it is typed"
                                               : "Add an Anthropic API key above to use this"
                                    enabled: unifiedSettings.dictationEnabled && unifiedSettings.dictationHasAnthropicKey
                                    checked: unifiedSettings.dictationCleanupEnabled
                                    onToggled: function(c) { unifiedSettings.settingChanged("dictationCleanupEnabled", c) }
                                }

                                Text {
                                    text: "Numbers"
                                    textFormat: Text.PlainText
                                    color: "#c0c0c0"
                                    font.pixelSize: 12
                                    Layout.topMargin: 4
                                }

                                Flow {
                                    objectName: "dictationNumberFormatFlow"
                                    Layout.fillWidth: true
                                    spacing: 6

                                    Repeater {
                                        model: unifiedSettings.dictationNumberFormats
                                        delegate: Rectangle {
                                            property bool isCurrent: unifiedSettings.dictationNumberFormat === modelData.id
                                            width: Math.max(72, numFmtLabel.implicitWidth + 28)
                                            height: 38
                                            radius: 6
                                            color: isCurrent ? "#2a4a6a" : (numFmtArea.containsMouse ? "#3a3a3a" : "#2a2a2a")
                                            border.color: isCurrent ? "#4a9eff" : "#444"
                                            border.width: 1
                                            Text {
                                                id: numFmtLabel
                                                anchors.centerIn: parent
                                                text: modelData.label
                                                textFormat: Text.PlainText
                                                color: isCurrent ? "#fff" : "#ccc"
                                                font.pixelSize: 13
                                            }
                                            MouseArea {
                                                id: numFmtArea
                                                anchors.fill: parent
                                                hoverEnabled: true
                                                cursorShape: Qt.PointingHandCursor
                                                onClicked: unifiedSettings.settingChanged("dictationNumberFormat", modelData.id)
                                            }
                                        }
                                    }
                                }

                                Text {
                                    text: "How I Speak"
                                    textFormat: Text.PlainText
                                    color: "#c0c0c0"
                                    font.pixelSize: 12
                                    Layout.topMargin: 4
                                }

                                Text {
                                    Layout.fillWidth: true
                                    text: "Words or habits Claude should know when cleaning up, like names, slurred sounds, or phrases you repeat. Sent to Anthropic with each cleanup or Write with AI request."
                                    textFormat: Text.PlainText
                                    color: "#888"
                                    font.pixelSize: 10
                                    wrapMode: Text.WordWrap
                                }

                                ScrollView {
                                    Layout.fillWidth: true
                                    Layout.preferredHeight: 80
                                    clip: true

                                    TextArea {
                                        id: dictationSpeechNotesField
                                        objectName: "dictationSpeechNotesField"
                                        text: unifiedSettings.dictationSpeechNotes
                                        wrapMode: TextArea.Wrap
                                        selectByMouse: true
                                        color: "#f0f0f0"
                                        font.pixelSize: 12
                                        selectionColor: "#4a9eff"
                                        selectedTextColor: "#fff"
                                        leftPadding: 8
                                        rightPadding: 8
                                        topPadding: 6
                                        bottomPadding: 6

                                        background: Rectangle {
                                            color: "#1a1a2a"
                                            radius: 6
                                            border.color: dictationSpeechNotesField.activeFocus ? "#4a9eff" : "#444"
                                            border.width: 1
                                        }
                                    }
                                }

                                Flow {
                                    Layout.fillWidth: true
                                    spacing: 6

                                    SettingsButton {
                                        objectName: "dictationSpeechNotesPasteButton"
                                        text: "Paste and Save"
                                        tone: "go"
                                        onClicked: {
                                            dictationSpeechNotesField.paste()
                                            unifiedSettings.settingChanged("dictationSpeechNotes", dictationSpeechNotesField.text)
                                        }
                                    }
                                    SettingsButton {
                                        text: "Save"
                                        onClicked: unifiedSettings.settingChanged("dictationSpeechNotes", dictationSpeechNotesField.text)
                                    }
                                    SettingsButton {
                                        text: "Clear"
                                        onClicked: {
                                            dictationSpeechNotesField.text = ""
                                            unifiedSettings.settingChanged("dictationSpeechNotes", "")
                                        }
                                    }
                                }
                            }
                        }

                        // -- Write with AI --
                        SettingsSection {
                            title: "Write with AI"
                            Layout.fillWidth: true

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 8

                                SettingsToggle {
                                    objectName: "dictationWritingToggle"
                                    Layout.fillWidth: true
                                    text: "Write with AI"
                                    description: unifiedSettings.dictationHasAnthropicKey
                                               ? "Say what you want written; a button in the suggestion bar shows a draft to insert, copy or discard"
                                               : "Add an Anthropic API key above to use this"
                                    enabled: unifiedSettings.dictationEnabled && unifiedSettings.dictationHasAnthropicKey
                                    checked: unifiedSettings.dictationWritingEnabled
                                    onToggled: function(c) { unifiedSettings.settingChanged("dictationWritingEnabled", c) }
                                }

                                Text {
                                    Layout.fillWidth: true
                                    text: "Your writing style (optional): describe how you write, so drafts sound like you."
                                    textFormat: Text.PlainText
                                    color: "#888"
                                    font.pixelSize: 10
                                    wrapMode: Text.WordWrap
                                }

                                ScrollView {
                                    Layout.fillWidth: true
                                    Layout.preferredHeight: 100
                                    clip: true

                                    TextArea {
                                        id: dictationStyleField
                                        objectName: "dictationStyleField"
                                        text: unifiedSettings.dictationWritingStyle
                                        wrapMode: TextArea.Wrap
                                        selectByMouse: true
                                        color: "#f0f0f0"
                                        font.pixelSize: 12
                                        selectionColor: "#4a9eff"
                                        selectedTextColor: "#fff"
                                        leftPadding: 8
                                        rightPadding: 8
                                        topPadding: 6
                                        bottomPadding: 6

                                        background: Rectangle {
                                            color: "#1a1a2a"
                                            radius: 6
                                            border.color: dictationStyleField.activeFocus ? "#4a9eff" : "#444"
                                            border.width: 1
                                        }
                                    }
                                }

                                Flow {
                                    Layout.fillWidth: true
                                    spacing: 6

                                    SettingsButton {
                                        objectName: "dictationStylePasteButton"
                                        text: "Paste and Save"
                                        tone: "go"
                                        onClicked: {
                                            dictationStyleField.paste()
                                            unifiedSettings.settingChanged("dictationWritingStyle", dictationStyleField.text)
                                        }
                                    }
                                    SettingsButton {
                                        text: "Save"
                                        onClicked: unifiedSettings.settingChanged("dictationWritingStyle", dictationStyleField.text)
                                    }
                                    SettingsButton {
                                        text: "Clear"
                                        onClicked: {
                                            dictationStyleField.text = ""
                                            unifiedSettings.settingChanged("dictationWritingStyle", "")
                                        }
                                    }
                                }
                            }
                        }

                        // -- History --
                        SettingsSection {
                            id: dictationHistorySection
                            objectName: "dictationHistorySection"
                            title: "History"
                            Layout.fillWidth: true

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 8

                                SettingsToggle {
                                    objectName: "dictationHistoryToggle"
                                    Layout.fillWidth: true
                                    text: "Keep dictation history"
                                    description: "Saves your recent dictations and their audio on this computer only, up to the limit below"
                                    enabled: unifiedSettings.dictationEnabled
                                    checked: unifiedSettings.dictationHistoryEnabled
                                    onToggled: function(c) { unifiedSettings.settingChanged("dictationHistoryEnabled", c) }
                                }

                                Text {
                                    text: "Storage limit"
                                    textFormat: Text.PlainText
                                    color: "#c0c0c0"
                                    font.pixelSize: 12
                                }

                                Flow {
                                    objectName: "dictationHistoryLimitFlow"
                                    Layout.fillWidth: true
                                    spacing: 6

                                    Repeater {
                                        model: unifiedSettings.dictationHistoryLimits
                                        delegate: Rectangle {
                                            property bool isCurrent: unifiedSettings.dictationHistoryLimitMb === modelData
                                            width: Math.max(72, histLimitLabel.implicitWidth + 28)
                                            height: 38
                                            radius: 6
                                            color: isCurrent ? "#2a4a6a" : (histLimitArea.containsMouse ? "#3a3a3a" : "#2a2a2a")
                                            border.color: isCurrent ? "#4a9eff" : "#444"
                                            border.width: 1
                                            Text {
                                                id: histLimitLabel
                                                anchors.centerIn: parent
                                                text: modelData === 0 ? "No limit" : modelData + " MB"
                                                textFormat: Text.PlainText
                                                color: isCurrent ? "#fff" : "#ccc"
                                                font.pixelSize: 13
                                            }
                                            MouseArea {
                                                id: histLimitArea
                                                anchors.fill: parent
                                                hoverEnabled: true
                                                cursorShape: Qt.PointingHandCursor
                                                onClicked: unifiedSettings.settingChanged("dictationHistoryLimit", modelData)
                                            }
                                        }
                                    }
                                }

                                Text {
                                    objectName: "dictationHistoryUsage"
                                    Layout.fillWidth: true
                                    text: {
                                        var used = Math.max(0, Math.round(unifiedSettings.dictationHistoryUsageBytes / 1048576))
                                        return unifiedSettings.dictationHistoryLimitMb === 0
                                            ? "Using " + used + " MB."
                                            : "Using " + used + " MB of " + unifiedSettings.dictationHistoryLimitMb + " MB. The oldest are deleted first."
                                    }
                                    textFormat: Text.PlainText
                                    color: "#888"
                                    font.pixelSize: 11
                                    wrapMode: Text.WordWrap
                                }

                                Text {
                                    objectName: "dictationHistoryEmpty"
                                    Layout.fillWidth: true
                                    visible: unifiedSettings.dictationHistoryCount === 0
                                             && unifiedSettings.dictationHistoryRecovery.files === 0
                                    text: "Nothing saved yet."
                                    textFormat: Text.PlainText
                                    color: "#888"
                                    font.pixelSize: 11
                                }

                                Text {
                                    objectName: "dictationHistoryRecovery"
                                    Layout.fillWidth: true
                                    visible: unifiedSettings.dictationHistoryRecovery.files > 0
                                    text: {
                                        var r = unifiedSettings.dictationHistoryRecovery
                                        var size = r.bytes < 1048576
                                                   ? "under 1 MB"
                                                   : Math.round(r.bytes / 1048576) + " MB"
                                        var what = r.recordings === 0 ? "Some saved history"
                                                   : r.recordings === 1 ? "1 recording"
                                                   : r.recordings + " recordings"
                                        return what + " could not be read (" + size + " kept)."
                                               + " Kept files count toward the storage used. The size"
                                               + " limit never removes them; only Clear all does."
                                    }
                                    textFormat: Text.PlainText
                                    color: "#888"
                                    font.pixelSize: 11
                                    wrapMode: Text.WordWrap
                                }

                                // A pending Delete or Clear all reverts on its own.
                                Timer {
                                    id: historyConfirmTimer
                                    interval: 4000
                                    running: unifiedSettings.dictationHistoryConfirm !== ""
                                    onTriggered: unifiedSettings.dictationHistoryConfirm = ""
                                }

                                Repeater {
                                    id: dictationHistoryRepeater
                                    objectName: "dictationHistoryRepeater"
                                    model: unifiedSettings.dictationHistory

                                    delegate: Rectangle {
                                        id: historyRow
                                        objectName: "dictationHistoryRow"
                                        property var entry: modelData
                                        property bool playing: unifiedSettings.dictationPlayingId === entry.id
                                        property bool confirming: unifiedSettings.dictationHistoryConfirm === entry.id
                                        Layout.fillWidth: true
                                        Layout.preferredHeight: historyCol.implicitHeight + 16
                                        radius: 6
                                        color: "#242434"
                                        border.color: "#3a3a4a"
                                        border.width: 1

                                        ColumnLayout {
                                            id: historyCol
                                            anchors.left: parent.left
                                            anchors.right: parent.right
                                            anchors.top: parent.top
                                            anchors.margins: 8
                                            spacing: 6

                                            RowLayout {
                                                Layout.fillWidth: true
                                                spacing: 8

                                                Text {
                                                    objectName: "dictationHistoryLabel"
                                                    text: historyRow.entry.purpose === "write" ? "Written" : "Dictated"
                                                    textFormat: Text.PlainText
                                                    color: historyRow.entry.purpose === "write" ? "#8ab4ff" : "#9fd89f"
                                                    font.pixelSize: 11
                                                    font.bold: true
                                                }
                                                Text {
                                                    Layout.fillWidth: true
                                                    text: {
                                                        var d = new Date(historyRow.entry.created)
                                                        return isNaN(d.getTime()) ? "" : d.toLocaleString(Qt.locale(), Locale.ShortFormat)
                                                    }
                                                    textFormat: Text.PlainText
                                                    color: "#999"
                                                    font.pixelSize: 11
                                                    elide: Text.ElideRight
                                                }
                                            }

                                            Text {
                                                objectName: "dictationHistoryText"
                                                Layout.fillWidth: true
                                                // A run that failed before anything was
                                                // transcribed keeps its audio and no text.
                                                text: historyRow.entry.result !== ""
                                                      ? historyRow.entry.result
                                                      : "Not transcribed. Play the audio to hear what was said."
                                                font.italic: historyRow.entry.result === ""
                                                textFormat: Text.PlainText
                                                color: historyRow.entry.result !== "" ? "#d8d8d8" : "#999"
                                                font.pixelSize: 12
                                                wrapMode: Text.WordWrap
                                                maximumLineCount: 2
                                                elide: Text.ElideRight
                                            }

                                            Flow {
                                                Layout.fillWidth: true
                                                spacing: 6

                                                SettingsButton {
                                                    objectName: "dictationHistoryPlay"
                                                    visible: historyRow.entry.hasAudio === true
                                                    text: historyRow.playing ? "Stop" : "Play"
                                                    onClicked: unifiedSettings.settingChanged(
                                                        historyRow.playing ? "dictationHistoryStop" : "dictationHistoryPlay",
                                                        historyRow.entry.id)
                                                }
                                                SettingsButton {
                                                    objectName: "dictationHistoryCopy"
                                                    visible: historyRow.entry.result !== ""
                                                    text: "Copy"
                                                    onClicked: unifiedSettings.settingChanged("dictationHistoryCopy", historyRow.entry.id)
                                                }
                                                SettingsButton {
                                                    objectName: "dictationHistoryReprocess"
                                                    // Shown only while AI cleanup is on: this sends
                                                    // the entry's text to Anthropic, and a stored key
                                                    // alone is not consent to that (the bridge and
                                                    // controller refuse it too).
                                                    visible: historyRow.entry.purpose === "dictate"
                                                             && historyRow.entry.raw !== ""
                                                             && unifiedSettings.dictationHasAnthropicKey
                                                             && unifiedSettings.dictationCleanupEnabled
                                                    text: "Reprocess"
                                                    onClicked: unifiedSettings.settingChanged("dictationHistoryReprocess", historyRow.entry.id)
                                                }
                                                SettingsButton {
                                                    objectName: "dictationHistoryDelete"
                                                    text: historyRow.confirming ? "Confirm delete" : "Delete"
                                                    tone: "danger"
                                                    onClicked: {
                                                        if (historyRow.confirming) {
                                                            unifiedSettings.dictationHistoryConfirm = ""
                                                            unifiedSettings.settingChanged("dictationHistoryDelete", historyRow.entry.id)
                                                        } else {
                                                            unifiedSettings.dictationHistoryConfirm = historyRow.entry.id
                                                        }
                                                    }
                                                }
                                                SettingsButton {
                                                    objectName: "dictationHistoryDeleteCancel"
                                                    visible: historyRow.confirming
                                                    text: "Cancel"
                                                    onClicked: unifiedSettings.dictationHistoryConfirm = ""
                                                }
                                            }
                                        }
                                    }
                                }

                                SettingsButton {
                                    objectName: "dictationHistoryShowMore"
                                    visible: unifiedSettings.dictationHistoryCount
                                             > unifiedSettings.dictationHistory.length
                                    text: {
                                        var left = unifiedSettings.dictationHistoryCount
                                                   - unifiedSettings.dictationHistory.length
                                        return "Show " + Math.min(unifiedSettings.dictationHistoryPageSize, left)
                                               + " more (" + left + " left)"
                                    }
                                    onClicked: unifiedSettings.settingChanged("dictationHistoryMore", true)
                                }

                                // Clear all is two-step, like Snippets delete:
                                // the first tap asks, the second does it.
                                Flow {
                                    Layout.fillWidth: true
                                    spacing: 6

                                    // The folder holds the WAV recordings too,
                                    // so a run can be kept or shared as a file.
                                    SettingsButton {
                                        objectName: "dictationHistoryOpenFolder"
                                        text: "Open Folder"
                                        onClicked: unifiedSettings.settingChanged("dictationHistoryOpenFolder", true)
                                    }
                                    SettingsButton {
                                        visible: unifiedSettings.dictationHistoryCount > 0
                                                 || unifiedSettings.dictationHistoryRecovery.files > 0
                                        objectName: "dictationHistoryClearAll"
                                        text: unifiedSettings.dictationHistoryConfirm === "*"
                                              ? "Yes, delete everything" : "Clear all"
                                        tone: "danger"
                                        onClicked: {
                                            if (unifiedSettings.dictationHistoryConfirm === "*") {
                                                unifiedSettings.dictationHistoryConfirm = ""
                                                unifiedSettings.settingChanged("dictationHistoryClear", true)
                                            } else {
                                                unifiedSettings.dictationHistoryConfirm = "*"
                                            }
                                        }
                                    }
                                    SettingsButton {
                                        objectName: "dictationHistoryClearCancel"
                                        visible: unifiedSettings.dictationHistoryConfirm === "*"
                                        text: "Keep them"
                                        onClicked: unifiedSettings.dictationHistoryConfirm = ""
                                    }
                                }
                            }
                        }
                    }

                    // Bottom spacer
                    Item { height: 4 }
                }
            }
        }
    }
}
