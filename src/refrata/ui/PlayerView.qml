import QtQuick
import QtQuick.Effects
import QtMultimedia
import "Utils.js" as U

Item {
    id: pv
    property bool fullscreen: false
    property string panel: ""          // tracks | speed | eq | adjust | sleep | chapters | info
    // picture geometry, per file (a new file starts straight): rotation in 90° steps, mirror,
    // zoom and a forced aspect ratio ("" = the video's own)
    property int videoRotation: 0
    property bool videoMirror: false
    property real videoZoom: 1
    property string videoAspect: ""
    property string geometryPath: ""
    // languages for the online subtitle search: the app's language first, then English
    property string subLanguages: {
        var m = { pt: "pt-br,pt-pt", en: "en", es: "es", fr: "fr", de: "de", it: "it", ru: "ru", pl: "pl", tr: "tr",
                  id: "id", hi: "hi", zh: "zh-cn", ja: "ja", ko: "ko" }
        var first = m[i18n.current] || "en"
        return first === "en" ? "en" : first + ",en"
    }
    function resetGeometry() { videoRotation = 0; videoMirror = false; videoZoom = 1; videoAspect = "" }
    function rotate(deg) { videoRotation = ((videoRotation + deg) % 360 + 360) % 360; poke() }
    property bool queueOpen: false
    property int fillMode: VideoOutput.PreserveAspectFit
    property bool controlsVisible: true
    property int glassTick: 0
    property bool alwaysOnTop: false
    signal toggleOnTop()
    property bool warm: false          // rendered off-screen once at startup (see Main.qml)
    signal minimize()
    signal toggleFullscreen()
    signal pipRequested()
    signal loadSubtitle()
    signal loadSecondSubtitle()

    // music mode keeps its dock on screen; video hides the chrome while playing
    readonly property bool idleHide: player.playing && !player.isAudio && panel === "" && !queueOpen && !pinned
    // mouse over the controls (time bar, button rows): they stay. Not the title block or the empty
    // width of the bottom block: a cursor resting beside the title still lets them go
    readonly property bool pinned: seekPin.engaged || leftPin.engaged || rightPin.engaged || musicPinned
    property bool musicPinned: false   // the mouse over the music dock (MusicStage.qml)
    // the timer only looks once: hiding allowed again (a panel closed, the mouse left the bar) counts anew
    onIdleHideChanged: if (idleHide) hideTimer.restart()
    function poke() { controlsVisible = true; hideTimer.restart() }
    function togglePanel(name) { panel = (panel === name ? "" : name); poke() }

    // ------------------------------------------------ Picture: presets and quick toggles
    // smooth motion, light boost and detail boost, set from the player (Splash's Picture²);
    // the same settings as Ajustes › Reprodução › Imagem. Presets: built in + the user's own,
    // kept in settings.json under "picturePresets" (settings.setValue keeps unknown keys).
    readonly property var builtinPresets: [
        { name: qsTr("Padrão"), motion: "off", light: 0, detail: 0, builtin: true },
        { name: qsTr("Filme"), motion: "60", light: 15, detail: 25, builtin: true },
        { name: qsTr("Anime"), motion: "max", light: 0, detail: 45, builtin: true },
        { name: qsTr("Esporte"), motion: "max", light: 10, detail: 30, builtin: true }
    ]
    property var userPresets: []
    function loadUserPresets() {
        var v = settings.value("picturePresets")
        // a list from Python reaches QML as a sequence, not a JS Array (Array.isArray is false)
        var out = []
        for (var i = 0; v && i < v.length; i++)
            if (v[i] && typeof v[i].name === "string") out.push(v[i])
        userPresets = out
    }
    Component.onCompleted: loadUserPresets()
    Connections { target: settings; function onChanged(key) { if (key === "picturePresets") pv.loadUserPresets() } }
    readonly property var allPresets: builtinPresets.concat(userPresets)
    // the preset the picture matches right now (-1: none, values set by hand)
    readonly property int presetIndex: {
        for (var i = 0; i < allPresets.length; i++) {
            var x = allPresets[i]
            if (x.motion === settings.smoothMotion && x.light === settings.lightBoost && x.detail === settings.detailBoost) return i
        }
        return -1
    }
    function applyPreset(i) {
        var x = allPresets[i]
        if (!x) return
        settings.smoothMotion = x.motion; settings.lightBoost = x.light; settings.detailBoost = x.detail
        if (x.motion !== "off") settings.setValue("smoothMotionLast", x.motion)
        if (x.light > 0) settings.setValue("lightBoostLast", x.light)
        if (x.detail > 0) settings.setValue("detailBoostLast", x.detail)
    }
    function cyclePreset() {
        var i = (presetIndex + 1) % allPresets.length
        applyPreset(i)
        pictureToast(qsTr("Predefinição: %1").arg(allPresets[i].name))
    }
    function saveUserPreset() {
        var list = userPresets.slice()
        var n = list.length + 1
        var names = list.map(function (x) { return x.name })
        while (names.indexOf(qsTr("Minha %1").arg(n)) >= 0) n++
        list.push({ name: qsTr("Minha %1").arg(n), motion: settings.smoothMotion, light: settings.lightBoost, detail: settings.detailBoost })
        settings.setValue("picturePresets", list)
    }
    function removeUserPreset(i) {
        var k = i - builtinPresets.length
        if (k < 0 || k >= userPresets.length) return
        var list = userPresets.slice(); list.splice(k, 1)
        settings.setValue("picturePresets", list)
    }
    // the switches remember the strength they had, like Splash's check boxes
    function setMotionOn(on) {
        if (on) settings.smoothMotion = settings.value("smoothMotionLast") || "60"
        else { if (settings.smoothMotion !== "off") settings.setValue("smoothMotionLast", settings.smoothMotion); settings.smoothMotion = "off" }
    }
    function setLightOn(on) {
        if (on) settings.lightBoost = settings.value("lightBoostLast") || 30
        else { if (settings.lightBoost > 0) settings.setValue("lightBoostLast", settings.lightBoost); settings.lightBoost = 0 }
    }
    function setDetailOn(on) {
        if (on) settings.detailBoost = settings.value("detailBoostLast") || 40
        else { if (settings.detailBoost > 0) settings.setValue("detailBoostLast", settings.detailBoost); settings.detailBoost = 0 }
    }
    function pictureToast(t) { if (typeof toast !== "undefined" && toast.show) toast.show(t) }
    // what the Picture button says: the frame rate going out while smooth motion works
    readonly property string pictureLabel: settings.smoothMotion === "off" ? qsTr("Realces")
        : pictureStatus.motion === "on" && pictureStatus.motionTo > 0 ? Math.round(pictureStatus.motionTo) + "p"
        : settings.smoothMotion === "max" ? qsTr("Máx") : settings.smoothMotion === "2x" ? "2x" : settings.smoothMotion + "p"

    readonly property bool shortcutsOn: visible && !warm && !player.isAudio
    Shortcut { sequence: "G"; enabled: pv.shortcutsOn; onActivated: pv.togglePanel("picture") }
    Shortcut {
        sequence: "V"; enabled: pv.shortcutsOn
        onActivated: {
            pv.setMotionOn(settings.smoothMotion === "off")
            pv.pictureToast(settings.smoothMotion === "off" ? qsTr("Movimento suave desligado") : qsTr("Movimento suave: %1").arg(settings.smoothMotion === "max" ? qsTr("taxa da tela") : settings.smoothMotion === "2x" ? "2x" : settings.smoothMotion + " fps"))
            pv.poke()
        }
    }
    Shortcut { sequence: "Shift+V"; enabled: pv.shortcutsOn; onActivated: { pv.cyclePreset(); pv.poke() } }
    onWidthChanged: Qt.callLater(function () { pv.glassTick++ })
    onHeightChanged: Qt.callLater(function () { pv.glassTick++ })
    onVisibleChanged: if (visible && !warm) { poke(); Qt.callLater(function () { pv.glassTick++ }) }

    SmoothTime { id: pvClock; active: pv.visible && !player.isAudio; frameSource: video.videoSink }
    // what is applied to the picture right now (Settings › Imagem and the Picture panel show it)
    readonly property var pictureStatus: ({
        video: !player.isAudio && player.currentPath !== "",
        hdr: video.hdr, hdrOut: video.hdrOut, outWhite: video.outWhite, outPeak: video.outPeak,
        rtx: video.rtxState, motion: video.motionState, motionFrom: player.videoFps * player.rate,
        motionTo: video.motionTo, light: video.light, detail: video.detail
    })
    // the mouse still over the picture: the controls go after 2 s (YouTube and Netflix wait 2-3 s,
    // mpv 1 s); the mouse gone from the window: after half a second (a moment's grace, so passing
    // over the edge does not make them blink)
    readonly property int idleHideMs: 2000
    readonly property int leaveHideMs: 500
    Timer {
        id: hideTimer
        interval: pv.idleHideMs
        onTriggered: if (pv.idleHide) pv.controlsVisible = false
    }
    Timer {
        id: leaveTimer
        interval: pv.leaveHideMs
        onTriggered: if (pv.idleHide && !rootHover.hovered) pv.controlsVisible = false
    }
    Connections {
        target: player
        function onStateChanged() { if (!player.playing) pv.controlsVisible = true; else hideTimer.restart() }
        function onMediaChanged() {
            if (player.currentPath !== pv.geometryPath) { pv.geometryPath = player.currentPath; pv.resetGeometry() }
        }
    }

    Rectangle { anchors.fill: parent; color: "black" }

    // Passive hover detection at the root: sees every mouse move, even while the
    // controls are fading out and their children own the hover.
    // Qt Quick re-sends hover on every rendered frame, so only react to real movement.
    HoverHandler {
        id: rootHover
        property point last: Qt.point(-1, -1)
        onHoveredChanged: if (hovered) leaveTimer.stop(); else if (pv.visible) leaveTimer.restart()
        onPointChanged: {
            // on the screen, not in the window: the window going full screen or maximized moves
            // the scene under a parked cursor, and that is not the user moving the mouse
            var p = pv.mapToGlobal(point.position)
            if (Math.abs(p.x - last.x) + Math.abs(p.y - last.y) >= 2) {
                last = Qt.point(p.x, p.y)
                if (pv.visible) {
                    pv.poke()
                    if (seek.previewEnabled) scrubPreview.prepare(player.currentPath, player.length)
                }
            }
        }
    }

    // ---------------------------------------------------------------- backdrop
    Item {
        id: backdrop
        anchors.fill: parent
        // the blurred cover is drawn larger than the view (no dark blur edges): keep it inside,
        // or it leaks above the player's top edge while the sheet slides
        clip: true

        Item {
            id: videoBox
            objectName: "videoBox"
            anchors.fill: parent
            visible: !player.isAudio
            // a forced aspect ratio: the picture is stretched into a box of that shape, fitted
            // (or cropped, with "Preencher") to the window
            readonly property real forced: {
                var a = pv.videoAspect.split(":")
                return a.length === 2 && +a[1] > 0 ? (+a[0]) / (+a[1]) : 0
            }
            readonly property bool crop: pv.fillMode === VideoOutput.PreserveAspectCrop
            // the picture, with smooth motion, HDR tone mapping and the boosts (VideoPipeline.qml)
            VideoPipeline {
                id: video
                objectName: "videoPipeline"
                anchors.centerIn: parent
                width: videoBox.forced > 0 ? (videoBox.crop ? Math.max(parent.width, parent.height * videoBox.forced)
                                                          : Math.min(parent.width, parent.height * videoBox.forced))
                                           : parent.width
                height: videoBox.forced > 0 ? width / videoBox.forced : parent.height
                fillMode: videoBox.forced > 0 ? VideoOutput.Stretch : pv.fillMode
                orientation: pv.videoRotation
                transform: Scale {
                    origin.x: video.width / 2; origin.y: video.height / 2
                    xScale: pv.videoZoom * (pv.videoMirror ? -1 : 1); yScale: pv.videoZoom
                }
                smoothMotion: settings.smoothMotion !== "off" && !player.isAudio && player.castingTo === ""
                maxFps: settings.smoothMotion === "60" ? 60 : settings.smoothMotion === "120" ? 120 : 0
                doubleRate: settings.smoothMotion === "2x"
                softFallback: settings.motionFallback === "blend"
                hdr: player.videoHdr === "pq" ? 1 : player.videoHdr === "hlg" ? 2 : 0
                srcPeak: player.videoPeak
                scene: player.hdrScene
                measure: settings.hdrDynamic
                hdrOut: typeof hdrout !== "undefined" && hdrout.screenHdr
                linearOut: typeof hdrout !== "undefined" && hdrout.active
                outWhite: typeof hdrout !== "undefined" ? hdrout.sdrWhite : 80
                outPeak: typeof hdrout !== "undefined" ? hdrout.peak : 0
                rtxVsr: settings.rtxVsr && appctl.nvidiaRtx
                rtxHdr: settings.rtxHdr && appctl.nvidiaRtx
                router: player.nativeRouter
                light: settings.lightBoost / 100
                detail: settings.detailBoost / 100
                sourceFps: player.videoFps * player.rate
                playing: player.playing
                onPairingChanged: player.setPairSinks(pairing ? video.videoSink : null, pairing ? video.videoSinkB : null)
                onPipelineDelay: (ms) => player.setPipelineDelay(ms)
                Connections { target: player; function onPairFrame(slot) { video.frameArrived(slot) } }
                Component.onCompleted: {
                    player.addSink(video.videoSink)
                    if (pairing) player.setPairSinks(video.videoSink, video.videoSinkB)
                }
                Component.onDestruction: {
                    player.setPairSinks(null, null)
                    player.setPipelineDelay(0)
                    player.removeSink(video.videoSink)
                }
            }
            // the second subtitle (top) or the subtitles made from the sound (bottom)
            SubOverlay {
                objectName: "subOverlay"
                anchors.fill: parent
                cues: JSON.parse(tools.cuesJson)
                visible: cues.length > 0
                time: pvClock.value
                atTop: tools.cuesName !== "ai"
                subStyle: player.subtitleStyle
            }
        }

        // music mode: the cover as a blurred, breathing colour field
        MusicBackdrop {
            objectName: "musicBackdrop"
            anchors.fill: parent
            visible: player.isAudio || pv.warm
            art: { library.revision; return player.artwork || library.thumbFor(player.currentPath) }
            seed: player.title
        }
    }

    Column {
        objectName: "castingBanner"
        anchors.centerIn: parent
        anchors.verticalCenterOffset: -60
        visible: player.castingTo !== ""
        spacing: 14
        Icon { anchors.horizontalCenter: parent.horizontalCenter; name: "cast"; size: 56; color: "white" }
        Text { anchors.horizontalCenter: parent.horizontalCenter; text: qsTr("Transmitindo para %1").arg(player.castingTo); color: "white"; font.family: theme.displayFont; font.pixelSize: 28; font.weight: Font.DemiBold }
        Text { anchors.horizontalCenter: parent.horizontalCenter; text: qsTr("Os controles daqui comandam a TV."); color: Qt.rgba(1, 1, 1, 0.65); font.pixelSize: 15 }
    }

    // loading spinner: only for loads that take a moment (no flash on every track change);
    // music mode shows its cards instead
    Timer { id: spinDelay; interval: 350; running: player.state === "loading" }
    Item {
        anchors.centerIn: parent
        width: 64; height: 64
        opacity: player.state === "loading" && (!spinDelay.running || player.resolving) && !player.isAudio ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: 200; easing.type: Easing.OutCubic } }
        visible: opacity > 0.01
        anchors.verticalCenterOffset: player.resolving ? -40 : 0
        z: 1   // above the scrims
        Rectangle {
            anchors.fill: parent; radius: 32; color: "transparent"
            border.width: 4; border.color: Qt.rgba(1, 1, 1, 0.15)
        }
        Item {
            anchors.fill: parent
            RotationAnimation on rotation { from: 0; to: 360; duration: 900; loops: Animation.Infinite; running: player.state === "loading" }
            Rectangle { x: 26; y: -2; width: 12; height: 12; radius: 6; color: theme.accent }
        }
    }

    // a YouTube/Vimeo… link: yt-dlp needs a few seconds to find the stream; say so right away
    Column {
        objectName: "resolvingBanner"
        z: 1   // above the scrims
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.verticalCenter: parent.verticalCenter
        anchors.verticalCenterOffset: 70
        width: Math.min(pv.width - 64, 560)
        spacing: 10
        opacity: player.resolving ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: 200; easing.type: Easing.OutCubic } }
        visible: opacity > 0.01
        Text {
            width: parent.width; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.Wrap
            text: player.resolvingSite ? qsTr("Abrindo link do %1…").arg(player.resolvingSite) : qsTr("Abrindo o link…")
            color: "white"; font.family: theme.displayFont; font.pixelSize: 24; font.weight: Font.DemiBold
        }
        Text {
            width: parent.width; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.Wrap
            text: qsTr("Procurando a melhor qualidade. Isso leva alguns segundos.")
            color: Qt.rgba(1, 1, 1, 0.65); font.pixelSize: 15
        }
        Item { width: 1; height: 6 }
        PillButton {
            objectName: "resolvingCancel"
            anchors.horizontalCenter: parent.horizontalCenter
            variant: "glass"; h: 40; text: qsTr("Cancelar")
            onClicked: player.stop()
        }
    }

    // ---------------------------------------------------------------- scrims
    Rectangle {
        anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
        height: 180
        opacity: chrome.opacity
        gradient: Gradient {
            GradientStop { position: 0; color: Qt.rgba(0, 0, 0, 0.55) }
            GradientStop { position: 1; color: "transparent" }
        }
    }
    Rectangle {
        anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom
        height: Math.min(pv.height * 0.7, 520)
        opacity: chrome.opacity
        visible: !player.isAudio   // the music backdrop carries its own vignette
        gradient: Gradient {
            GradientStop { position: 0; color: "transparent" }
            GradientStop { position: 0.4; color: Qt.rgba(0, 0, 0, 0.55) }
            GradientStop { position: 1; color: Qt.rgba(0, 0, 0, 0.92) }
        }
    }

    // ---------------------------------------------------- activity mouse area
    MouseArea {
        id: activity
        anchors.fill: parent
        hoverEnabled: true
        acceptedButtons: Qt.LeftButton
        cursorShape: pv.controlsVisible ? Qt.ArrowCursor : Qt.BlankCursor
        onClicked: {
            if (pv.panel !== "") { pv.panel = ""; return }
            // music mode: the cards and the dock are the controls; a stray click on the
            // backdrop must not pause the song
            if (!player.isAudio) {
                // what the click means is decided now, from what is on screen: applied 230 ms later
                // (a double click is full screen), a plain toggle went over whatever happened in
                // between (the Space preview pausing the player: the click then set it playing)
                clickTimer.wantPlay = !(player.state === "playing" || player.state === "loading")
                clickTimer.restart()
            }
        }
        onDoubleClicked: { clickTimer.stop(); pv.toggleFullscreen() }
        onWheel: (w) => { player.volume = player.volume + (w.angleDelta.y > 0 ? 5 : -5); pv.poke() }
        Timer {
            id: clickTimer
            property bool wantPlay: false
            interval: 230
            onTriggered: {
                var on = player.state === "playing" || player.state === "loading"
                if (wantPlay && !on) player.play()
                else if (!wantPlay && on) player.pause()
                pv.poke()
            }
        }
    }

    // ------------------------------------------------------- music mode stage
    MusicStage {
        id: musicStage
        anchors.fill: parent
        visible: player.isAudio || pv.warm
        pv: pv
        backdrop: backdrop
        sideInset: pv.queueOpen ? queuePanel.width + 32 : 0
    }

    // ---------------------------------------------------------------- chrome
    Item {
        id: chrome
        objectName: "chrome"
        anchors.fill: parent
        opacity: pv.controlsVisible ? 1 : 0
        visible: opacity > 0
        // out a little quicker than in: going away needs no attention
        Behavior on opacity { NumberAnimation { duration: pv.controlsVisible ? 260 : 200; easing.type: Easing.OutCubic } }

        // ---- top-left
        Row {
            x: 32; y: 28
            spacing: 12
            GlassPanel {
                width: 52; height: 52; backdrop: backdrop; geometryTick: pv.glassTick
                IconButton { objectName: "pvMinimize"; anchors.centerIn: parent; icon: "down"; onMedia: true; size: 52; iconSize: 16; tip: qsTr("Minimizar"); onClicked: pv.minimize() }
            }
            GlassPanel {
                width: tl.width + 12; height: 52; backdrop: backdrop; geometryTick: pv.glassTick
                Row {
                    id: tl
                    anchors.centerIn: parent
                    IconButton { objectName: "pvSnapshot"; visible: !player.isAudio; icon: "camera"; onMedia: true; size: 44; iconSize: 16; tip: qsTr("Capturar quadro (S)"); onClicked: player.snapshot() }
                    IconButton {
                        objectName: "pvAspect"
                        visible: !player.isAudio
                        icon: "aspect"; onMedia: true; size: 44; iconSize: 16
                        tip: [qsTr("Ajustar à tela"), qsTr("Preencher tela"), qsTr("Esticar")][[VideoOutput.PreserveAspectFit, VideoOutput.PreserveAspectCrop, VideoOutput.Stretch].indexOf(pv.fillMode)]
                        onClicked: {
                            var modes = [VideoOutput.PreserveAspectFit, VideoOutput.PreserveAspectCrop, VideoOutput.Stretch]
                            pv.fillMode = modes[(modes.indexOf(pv.fillMode) + 1) % 3]
                        }
                    }
                    IconButton { objectName: "pvPip"; visible: !player.isAudio; icon: "pip"; motion: "pop"; onMedia: true; size: 44; iconSize: 16; enabled: player.castingTo === ""; tip: qsTr("Picture-in-picture (Ctrl+P)"); onClicked: pv.pipRequested() }
                    IconButton { objectName: "pvOnTop"; icon: "pin"; motion: "drop"; onMedia: true; size: 44; iconSize: 16; checked: pv.alwaysOnTop; tip: pv.alwaysOnTop ? qsTr("Sempre no topo: ligado (T)") : qsTr("Sempre no topo (T)"); onClicked: pv.toggleOnTop() }
                    IconButton { objectName: "pvCast"; icon: "cast"; onMedia: true; size: 44; iconSize: 16; checked: pv.panel === "cast" || player.castingTo !== ""; tip: player.castingTo ? qsTr("Transmitindo para %1").arg(player.castingTo) : qsTr("Transmitir para a TV"); onClicked: { player.startCastDiscovery(); pv.togglePanel("cast") } }
                    IconButton { objectName: "pvInfo"; icon: "info"; onMedia: true; size: 44; iconSize: 16; checked: pv.panel === "info"; tip: qsTr("Informações da mídia (I)"); onClicked: pv.togglePanel("info") }
                    IconButton { objectName: "pvReveal"; icon: "explorer"; onMedia: true; size: 44; iconSize: 16; tip: (appctl.platform === "windows" ? qsTr("Mostrar no Explorer") : qsTr("Mostrar na pasta")); enabled: player.currentPath.indexOf("://") < 0; onClicked: appctl.reveal(player.currentPath) }
                }
            }
        }

        // ---- top-right: volume
        GlassPanel {
            visible: !player.isAudio   // music mode has the volume in its dock
            anchors.right: parent.right; anchors.rightMargin: 32; y: 28
            width: vrow.width + 28; height: 52
            backdrop: backdrop; geometryTick: pv.glassTick
            Row {
                id: vrow
                anchors.centerIn: parent
                spacing: 6
                MiniSlider {
                    objectName: "pvVolume"
                    width: 150; anchors.verticalCenter: parent.verticalCenter
                    from: 0; to: 150; value: player.muted ? 0 : player.volume
                    onMedia: true; accent: "white"
                    mark: 100; boostColor: theme.accent   // above 100 % libVLC amplifies in software (applies with a lag)
                    onMoved: (v) => player.volume = v
                }
                Text {
                    width: 40; anchors.verticalCenter: parent.verticalCenter
                    text: player.muted ? "0%" : player.volume + "%"
                    color: player.volume > 100 ? theme.accent : "white"
                    font.pixelSize: 12; font.weight: Font.DemiBold; horizontalAlignment: Text.AlignRight
                    font.features: { "tnum": 1 }
                }
                IconButton {
                    objectName: "pvMute"
                    anchors.verticalCenter: parent.verticalCenter
                    icon: player.muted || player.volume === 0 ? "mute" : player.volume < 34 ? "vol1" : player.volume < 67 ? "vol2" : "volume"
                    onMedia: true; size: 40; iconSize: 16
                    onClicked: player.toggleMute()
                }
            }
        }

        // ---- center transport
        Row {
            anchors.centerIn: parent
            // rises when the bottom block grows into the middle (a low window, its buttons on two lines)
            anchors.verticalCenterOffset: player.isAudio ? 9999 : Math.min(0, bottom.y - 24 - (parent.height / 2 + height / 2))
            visible: !player.isAudio && !player.resolving   // a link opening has its own message there
            spacing: 36
            SkipButton { objectName: "pvSkipBack"; anchors.verticalCenter: parent.verticalCenter; size: 64; backdrop: backdrop; onClicked: { player.skip(-10000); pv.poke() } }
            GlassPanel {
                objectName: "bigPlay"
                width: 96; height: 96
                backdrop: backdrop; geometryTick: pv.glassTick
                tint: pma.containsMouse ? Qt.rgba(1, 1, 1, 0.22) : Qt.rgba(0.1, 0.1, 0.12, 0.35)
                scale: pma.pressed ? 0.92 : 1
                Behavior on scale { NumberAnimation { duration: 120; easing.type: Easing.OutCubic } }
                PlayGlyph { anchors.centerIn: parent; anchors.horizontalCenterOffset: player.playing ? 0 : 3; size: 36; playing: player.playing }
                MouseArea { id: pma; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: { player.togglePlay(); pv.poke() } }
            }
            SkipButton { objectName: "pvSkipFwd"; anchors.verticalCenter: parent.verticalCenter; forward: true; size: 64; backdrop: backdrop; onClicked: { player.skip(10000); pv.poke() } }
        }

        // ---- bottom block
        Column {
            id: bottom
            visible: !player.isAudio   // music mode: MusicStage's dock
            anchors.left: parent.left; anchors.right: parent.right
            anchors.bottom: parent.bottom
            anchors.leftMargin: 48; anchors.rightMargin: pv.queueOpen ? 48 + queuePanel.width + 24 : 48
            anchors.bottomMargin: 36
            spacing: 18
            Behavior on anchors.rightMargin { NumberAnimation { duration: 300; easing.type: Easing.OutCubic } }
            // The buttons' labels show only while both rows fit side by side with them, measured in the
            // language on screen (a fixed width let them run into each other between 1180 and ~1300 px,
            // and sooner in longer languages). Decided with some slack, not by a binding: the rows'
            // width depends on the decision itself.
            property bool compact: false
            // narrower still (the queue panel open on a small window): the right-hand buttons move up
            // to a line of their own instead of running into the left-hand ones
            property bool stacked: false
            readonly property real labelExtra: {
                var w = 0
                function add(m, on) { if (on) w += m.advanceWidth + 20 }   // text + spacing + wider padding
                add(mTracks, true); add(mEq, true); add(mAdjust, !player.isAudio)
                add(mChapters, player.chapters.length > 0)
                add(mTools, !player.isAudio && player.currentPath !== "" && !/^\w+:\/\//.test(player.currentPath))
                add(mSleep, player.sleepMinutes <= 0); add(mQueue, true)
                return w
            }
            function relayout() {
                var rows = leftRow.width + rightRow.width + 32
                if (!compact && rows > width) compact = true
                else if (compact && !stacked && rows > width) stacked = true
                else if (stacked && rows + 12 <= width) stacked = false
                else if (compact && !stacked && rows + labelExtra + 12 <= width) compact = false
            }
            onWidthChanged: Qt.callLater(relayout)
            onLabelExtraChanged: Qt.callLater(relayout)
            TextMetrics { id: mTracks; font.pixelSize: 14; font.weight: Font.DemiBold; text: qsTr("Faixas") }
            TextMetrics { id: mEq; font.pixelSize: 14; font.weight: Font.DemiBold; text: qsTr("Equalizador") }
            TextMetrics { id: mAdjust; font.pixelSize: 14; font.weight: Font.DemiBold; text: qsTr("Imagem") }
            TextMetrics { id: mChapters; font.pixelSize: 14; font.weight: Font.DemiBold; text: qsTr("Capítulos") }
            TextMetrics { id: mTools; font.pixelSize: 14; font.weight: Font.DemiBold; text: qsTr("Ferramentas") }
            TextMetrics { id: mSleep; font.pixelSize: 14; font.weight: Font.DemiBold; text: qsTr("Timer") }
            TextMetrics { id: mQueue; font.pixelSize: 14; font.weight: Font.DemiBold; text: qsTr("A seguir") }

            // title block fades out while a popover panel covers it
            Text {
                opacity: pv.panel === "" ? 1 : 0
                Behavior on opacity { NumberAnimation { duration: 160; easing.type: Easing.OutCubic } }
                text: player.isAudio ? qsTr("OUVINDO AGORA") : qsTr("REPRODUZINDO AGORA")
                color: theme.accent
                font.pixelSize: 12; font.weight: Font.Bold; font.letterSpacing: 2.4
            }
            Text {
                opacity: pv.panel === "" ? 1 : 0
                Behavior on opacity { NumberAnimation { duration: 160; easing.type: Easing.OutCubic } }
                width: parent.width * 0.75
                text: player.title || "—"
                color: "white"
                font.family: theme.displayFont
                font.pixelSize: Math.min(64, Math.max(34, pv.width / 26))
                font.weight: Font.Bold
                font.letterSpacing: -1.2
                elide: Text.ElideRight
                maximumLineCount: 2
                wrapMode: Text.WordWrap
                lineHeight: 0.95
            }
            Row {
                spacing: 12
                Text {
                    text: {
                        var parts = []
                        if (player.artist) parts.push(player.artist)
                        if (player.album) parts.push(player.album)
                        var p = player.currentPath
                        if (p && p.indexOf("://") < 0) parts.push(p.split(".").pop().toUpperCase())
                        if (player.videoWidth > 0 && !player.isAudio) parts.push(player.videoWidth + " × " + player.videoHeight)
                        if (player.queueCount > 1) parts.push(qsTr("%1 de %2").arg(player.currentIndex + 1).arg(player.queueCount))
                        return parts.join("   ·   ")
                    }
                    color: Qt.rgba(1, 1, 1, 0.7)
                    font.pixelSize: 15
                    opacity: pv.panel === "" ? 1 : 0
                    Behavior on opacity { NumberAnimation { duration: 160; easing.type: Easing.OutCubic } }
                }
                // an HDR video: green when it is shown in real HDR, grey when converted to SDR
                Rectangle {
                    objectName: "pvHdrBadge"
                    readonly property bool real: pv.pictureStatus.hdrOut
                    visible: pv.pictureStatus.video && pv.pictureStatus.hdr > 0
                    anchors.verticalCenter: parent.verticalCenter
                    width: hdrText.implicitWidth + 16; height: 22; radius: 11
                    opacity: pv.panel === "" ? 1 : 0
                    color: real ? "#3ecf7a" : Qt.rgba(1, 1, 1, 0.18)
                    Text { id: hdrText; anchors.centerIn: parent; text: parent.real ? "HDR" : "HDR → SDR"; color: parent.real ? "#08150d" : "white"; font.pixelSize: 11; font.weight: Font.Bold }
                }
            }
            Item { width: 1; height: 2 }

            // seek
            Item {
                width: parent.width; height: 24
                PinHover { id: seekPin }
                Text {
                    id: tcur
                    anchors.verticalCenter: parent.verticalCenter
                    text: U.time(seek.dragging ? seek.dragValue : player.time)
                    color: "white"; font.pixelSize: 13; font.weight: Font.DemiBold
                    font.features: { "tnum": 1 }
                    width: 64
                }
                SeekBar {
                    id: seek
                    objectName: "seekBar"
                    anchors.left: tcur.right; anchors.right: tlen.left
                    anchors.leftMargin: 8; anchors.rightMargin: 8
                    anchors.verticalCenter: parent.verticalCenter
                    value: pvClock.value; to: Math.max(1, player.length)
                    loopA: player.loopA; loopB: player.loopB
                    chapters: player.chapters
                    marks: tools.bookmarks
                    enabled: player.seekable
                    previewEnabled: player.hasMedia && !player.isAudio && player.seekable && player.length > 0 && player.currentPath !== "" && !/^https?:/i.test(player.currentPath)
                    previewAspect: videoBox.forced > 0 ? videoBox.forced
                                   : (player.videoWidth > 0 && player.videoHeight > 0
                                      ? ((pv.videoRotation % 180 !== 0) ? player.videoHeight / player.videoWidth : player.videoWidth / player.videoHeight) : 0)
                    previewRotation: pv.videoRotation
                    previewMirror: pv.videoMirror
                    onPreviewRequested: (ms) => {
                        var src = scrubPreview.request(player.currentPath, player.length, ms)
                        if (src) previewSource = src
                    }
                    onScrub: (ms) => player.scrub(ms)      // the picture follows the drag
                    onSeekRequested: (ms) => player.seek(ms)
                }
                Connections {
                    target: scrubPreview
                    function onPreviewReady(path, bucketMs, url) {
                        if (path === player.currentPath && seek.active) {
                            var cur = scrubPreview.request(player.currentPath, player.length, seek.hoverMs)
                            seek.previewSource = cur || url
                        }
                    }
                }
                Connections {
                    target: player
                    function onCurrentPathChanged() { seek.previewSource = ""; scrubPreview.clear() }
                    function onHasMediaChanged() { if (!player.hasMedia) { seek.previewSource = ""; scrubPreview.clear() } }
                }
                Text {
                    id: tlen
                    objectName: "pvTimeLabel"
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    width: 72; horizontalAlignment: Text.AlignRight
                    property bool remaining: false
                    text: player.length > 0 ? (remaining ? "−" + U.time(player.length - player.time) : U.time(player.length))
                                            : player.state === "loading" ? "" : qsTr("AO VIVO")
                    color: Qt.rgba(1, 1, 1, 0.75); font.pixelSize: 13; font.weight: Font.DemiBold
                    font.features: { "tnum": 1 }
                    MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: parent.remaining = !parent.remaining }
                }
            }

            // buttons row (two lines when stacked)
            Item {
                width: parent.width; height: bottom.stacked ? 48 * 2 + 8 : 48
                Row {
                    id: leftRow
                    spacing: 8
                    y: parent.height - 48 + (48 - height) / 2
                    onWidthChanged: Qt.callLater(bottom.relayout)
                    PinHover { id: leftPin }
                    IconButton { objectName: "pvPrev"; icon: "prev"; onMedia: true; size: 44; iconSize: 15; tip: qsTr("Anterior (P)"); onClicked: player.previous() }
                    IconButton { objectName: "pvNext"; icon: "next"; onMedia: true; size: 44; iconSize: 15; tip: qsTr("Próximo (N)"); onClicked: player.next() }
                    Item { width: 8; height: 1 }
                    PillButton { objectName: "pvTracks"; variant: "glass"; icon: "cc"; text: bottom.compact ? "" : qsTr("Faixas"); h: 44; checked: pv.panel === "tracks"; onClicked: pv.togglePanel("tracks") }
                    PillButton { objectName: "pvSpeed"; variant: "glass"; icon: "speed"; text: player.rate.toFixed(2).replace(/\.?0+$/, "") + "×"; h: 44; checked: pv.panel === "speed"; onClicked: pv.togglePanel("speed") }
                    PillButton { objectName: "pvEq"; variant: "glass"; icon: "eq"; text: bottom.compact ? "" : qsTr("Equalizador"); h: 44; checked: pv.panel === "eq"; onClicked: pv.togglePanel("eq") }
                    PillButton { objectName: "pvPicture"; variant: "glass"; icon: "picture"; text: pv.pictureLabel; h: 44; visible: !player.isAudio; checked: pv.panel === "picture"; onClicked: pv.togglePanel("picture") }
                    PillButton { objectName: "pvAdjust"; variant: "glass"; icon: "brightness"; text: bottom.compact ? "" : qsTr("Imagem"); h: 44; visible: !player.isAudio; checked: pv.panel === "adjust"; onClicked: pv.togglePanel("adjust") }
                    PillButton { objectName: "pvChapters"; variant: "glass"; icon: "chapters"; visible: player.chapters.length > 0; text: bottom.compact ? "" : qsTr("Capítulos"); h: 44; checked: pv.panel === "chapters"; onClicked: pv.togglePanel("chapters") }
                    PillButton { objectName: "pvTools"; variant: "glass"; icon: "star"; visible: !player.isAudio && player.currentPath !== "" && !/^\w+:\/\//.test(player.currentPath); text: bottom.compact ? "" : qsTr("Ferramentas"); h: 44; checked: pv.panel === "tools"; onClicked: pv.togglePanel("tools") }
                    PillButton { objectName: "pvSleep"; variant: "glass"; icon: "timer"; text: player.sleepMinutes > 0 ? qsTr("%1 min").arg(player.sleepMinutes) : (bottom.compact ? "" : qsTr("Timer")); h: 44; checked: pv.panel === "sleep"; onClicked: pv.togglePanel("sleep") }
                }
                Row {
                    id: rightRow
                    anchors.right: parent.right
                    y: (48 - height) / 2
                    spacing: 6
                    onWidthChanged: Qt.callLater(bottom.relayout)
                    PinHover { id: rightPin }
                    IconButton { objectName: "pvShuffle"; icon: "shuffle"; onMedia: true; size: 44; iconSize: 15; checked: player.shuffle; tip: qsTr("Aleatório"); onClicked: player.toggleShuffle() }
                    IconButton { objectName: "pvLoop"; label: "A-B"; motion: "pop"; onMedia: true; size: 44; iconSize: 15; checked: player.loopA >= 0
                                 tip: player.loopB >= 0 ? qsTr("Repetindo o trecho: L desliga") : player.loopA >= 0 ? qsTr("Marque o fim do trecho (L)") : qsTr("Repetir um trecho, A-B (L)"); onClicked: player.cycleLoop() }
                    IconButton { objectName: "pvRepeat"; icon: player.repeat === 2 ? "repeat1" : "repeat"; onMedia: true; size: 44; iconSize: 15; checked: player.repeat > 0; tip: [qsTr("Repetir: desligado"), qsTr("Repetir: tudo"), qsTr("Repetir: um")][player.repeat]; onClicked: player.cycleRepeat() }
                    PillButton { objectName: "pvQueue"; variant: "glass"; icon: "queue"; text: bottom.compact ? "" : qsTr("A seguir"); h: 44; checked: pv.queueOpen; onClicked: { pv.queueOpen = !pv.queueOpen; pv.poke() } }
                    IconButton { objectName: "pvFullscreen"; icon: pv.fullscreen ? "exitfull" : "fullscreen"; onMedia: true; size: 44; iconSize: 15; tip: qsTr("Tela cheia (F)"); onClicked: pv.toggleFullscreen() }
                }
            }
        }
    }

    // ---------------------------------------------------------- popover panels
    // One look for every panel: a title, then groups separated by thin dividers, each group with a
    // heading in plain case, an optional line of help and its controls. What is on is in the accent
    // colour; buttons shrink a little while pressed.
    // "mouse over the controls", but only once the mouse moves over them: the controls sliding in
    // (or fading in) under a parked cursor is not the user reaching for them. Movement is measured on
    // the screen: the window going full screen moves the scene under a parked cursor.
    component PinHover: HoverHandler {
        property point last
        property bool armed: false
        property bool engaged: false
        onHoveredChanged: { armed = false; if (!hovered) engaged = false }
        onPointChanged: {
            if (!hovered || engaged) return
            var p = parent.mapToGlobal(point.position)
            if (!armed) { last = Qt.point(p.x, p.y); armed = true; return }
            if (Math.abs(p.x - last.x) + Math.abs(p.y - last.y) >= 2) engaged = true
        }
    }
    component PanelTitle: Text { color: "white"; font.family: theme.displayFont; font.pixelSize: 22; font.weight: Font.DemiBold; elide: Text.ElideRight }
    component Caption: Text {
        width: parent ? parent.width : implicitWidth
        color: Qt.rgba(1, 1, 1, 0.94); font.pixelSize: 14; font.weight: Font.DemiBold; elide: Text.ElideRight
    }
    component Hint: Text {
        width: parent ? parent.width : 240
        color: Qt.rgba(1, 1, 1, 0.64); font.pixelSize: 13; wrapMode: Text.WordWrap; lineHeight: 1.12
    }
    component Divider: Item {
        width: parent ? parent.width : 1; height: 17
        Rectangle { anchors.verticalCenter: parent.verticalCenter; width: parent.width; height: 1; color: Qt.rgba(1, 1, 1, 0.11) }
    }
    // a column of a panel, with a vertical rule on its left when another column stands beside it
    // (none when a narrow window wrapped the columns). The rule sits outside the stack of content:
    // inside a Column it was laid out as one more item, as tall as the column, and pushed the
    // content out of sight.
    component PanelColumn: Item {
        id: pcol
        default property alias content: pinner.data
        property alias spacing: pinner.spacing
        width: 300
        height: pinner.implicitHeight
        Rectangle { x: -13; width: 1; height: pcol.height; color: Qt.rgba(1, 1, 1, 0.11); visible: pcol.x > 0 }
        Column { id: pinner; width: pcol.width; spacing: 6 }
    }
    component Chip: Rectangle {
        id: chip
        property string text: ""
        property string icon: ""
        property bool selected: false
        property bool primary: false            // the main action of its group
        signal clicked()
        width: Math.max(44, crow.implicitWidth + 28); height: 38; radius: height / 2
        color: selected ? theme.accent : primary ? Qt.rgba(1, 1, 1, 0.92)
               : cm.containsMouse ? Qt.rgba(1, 1, 1, 0.17) : Qt.rgba(1, 1, 1, 0.08)
        border.width: selected || primary ? 0 : 1
        border.color: Qt.rgba(1, 1, 1, 0.10)
        opacity: enabled ? 1 : 0.45
        scale: cm.pressed ? 0.97 : 1
        Behavior on scale { NumberAnimation { duration: 120; easing.type: Easing.OutCubic } }
        Behavior on color { ColorAnimation { duration: 120 } }
        Row {
            id: crow
            anchors.centerIn: parent
            spacing: 7
            Icon { visible: chip.icon !== ""; name: chip.icon; size: 14; anchors.verticalCenter: parent.verticalCenter; color: chip.primary && !chip.selected ? "#111" : "white" }
            Text { id: ct; anchors.verticalCenter: parent.verticalCenter; text: chip.text; color: chip.primary && !chip.selected ? "#111" : "white"; font.pixelSize: 13; font.weight: Font.DemiBold }
        }
        MouseArea { id: cm; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: chip.clicked() }
    }
    component TrackItem: Rectangle {
        id: ti
        property string text: ""
        property bool selected: false
        signal clicked()
        width: parent ? parent.width : 200; height: 40; radius: 12
        color: ti.selected ? Qt.rgba(1, 1, 1, 0.10) : tm.containsMouse ? Qt.rgba(1, 1, 1, 0.06) : "transparent"
        Behavior on color { ColorAnimation { duration: 100 } }
        Rectangle { x: 0; width: 3; height: 18; radius: 1.5; anchors.verticalCenter: parent.verticalCenter; color: theme.accent; visible: ti.selected }
        Icon { x: 12; anchors.verticalCenter: parent.verticalCenter; name: "check"; size: 13; color: theme.accent; visible: ti.selected }
        Text { x: 34; anchors.verticalCenter: parent.verticalCenter; width: parent.width - 44; elide: Text.ElideRight; text: ti.text; color: ti.selected ? "white" : Qt.rgba(1, 1, 1, 0.82); font.pixelSize: 14; font.weight: ti.selected ? Font.DemiBold : Font.Normal }
        MouseArea { id: tm; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: ti.clicked() }
    }
    component Stepper: Row {
        id: st
        property int value: 0
        property string unit: "ms"
        signal changed(int v)
        spacing: 8
        Chip { text: "−"; onClicked: st.changed(st.value - 100) }
        Text { width: 84; anchors.verticalCenter: parent.verticalCenter; horizontalAlignment: Text.AlignHCenter; text: (st.value > 0 ? "+" : "") + st.value + " " + st.unit; color: st.value !== 0 ? theme.accent : "white"; font.pixelSize: 14; font.weight: Font.DemiBold; font.features: { "tnum": 1 } }
        Chip { text: "+"; onClicked: st.changed(st.value + 100) }
        Chip { text: qsTr("Zerar"); visible: st.value !== 0; onClicked: st.changed(0) }
    }
    // a toggle with what it does: title, one line of explanation
    component ToggleLine: Item {
        id: tl
        property string title: ""
        property string desc: ""
        property alias checked: tsw.checked
        property alias toggleName: tsw.objectName
        signal toggled(bool on)
        width: parent ? parent.width : 300
        height: Math.max(tsw.height, tcol.implicitHeight)
        Toggle { id: tsw; anchors.top: parent.top; onToggled: (on) => tl.toggled(on) }
        Column {
            id: tcol
            x: tsw.width + 12; width: parent.width - x
            spacing: 2
            Text { width: parent.width; text: tl.title; color: "white"; font.pixelSize: 14; font.weight: Font.DemiBold; wrapMode: Text.WordWrap }
            Text { width: parent.width; visible: tl.desc !== ""; text: tl.desc; color: Qt.rgba(1, 1, 1, 0.62); font.pixelSize: 13; wrapMode: Text.WordWrap }
        }
    }
    // what a feature is doing right now: a coloured dot and a line ("on" green, "paused" amber)
    component StatusLine: Row {
        property string text: ""
        property string kind: "idle"
        visible: text !== ""
        width: parent ? parent.width : 300
        spacing: 8
        Rectangle {
            width: 8; height: 8; radius: 4; y: 5
            color: parent.kind === "on" ? "#3ecf7a" : parent.kind === "paused" ? "#f0b43c" : Qt.rgba(1, 1, 1, 0.4)
        }
        Text { width: parent.width - 16; text: parent.text; color: parent.kind === "on" ? "white" : Qt.rgba(1, 1, 1, 0.72); font.pixelSize: 13; wrapMode: Text.WordWrap }
    }

    GlassPanel {
        id: popover
        objectName: "popover"
        visible: opacity > 0
        opacity: pv.panel !== "" && pv.controlsVisible ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
        x: player.isAudio ? Math.max(32, (pv.width - (pv.queueOpen ? queuePanel.width + 32 : 0) - width) / 2) : 48 + 120
        anchors.bottom: parent.bottom
        // above the time bar (margin 36 + buttons 48 + spacing 18 + bar 24): it used to cover the bar
        anchors.bottomMargin: player.isAudio ? musicStage.dockBottom + musicStage.dockH + 16 : 36 + 48 + 18 + 24 + 14
        width: Math.min(player.isAudio ? pv.width - 64 : pv.width - 168 - 24, pv.panel === "eq" ? 620 : pv.panel === "tracks" ? 1040 : pv.panel === "adjust" ? 820
               : pv.panel === "tools" ? 780 : pv.panel === "picture" ? 520
               : pv.panel === "info" ? 560 : pv.panel === "chapters" ? 460 : pv.panel === "subs" ? 640 : 420)
        // never taller than the room above the controls: the content scrolls instead
        height: Math.min(panelLoader.item ? panelLoader.item.implicitHeight + 56 : 100, Math.max(160, pv.height - anchors.bottomMargin - 16))
        radius: 28
        backdrop: backdrop
        geometryTick: pv.glassTick + width + height
        // dark enough to read over any picture (at 0.66 a bright scene washed the text out)
        tint: Qt.rgba(0.07, 0.07, 0.09, 0.82)
        blurMax: 64
        MouseArea { anchors.fill: parent; hoverEnabled: true; onPositionChanged: pv.poke(); onWheel: (w) => { w.accepted = true; pv.poke() } }
        Flickable {
            id: panelScroll
            x: 28; y: 28
            width: parent.width - 56; height: parent.height - 56
            clip: contentHeight > height
            interactive: contentHeight > height
            boundsBehavior: Flickable.StopAtBounds
            contentHeight: panelLoader.item ? panelLoader.item.implicitHeight : 0
        Loader {
            id: panelLoader
            width: panelScroll.width
            sourceComponent: pv.panel === "tracks" ? tracksPanel : pv.panel === "speed" ? speedPanel
                             : pv.panel === "eq" ? eqPanel : pv.panel === "adjust" ? adjustPanel
                             : pv.panel === "sleep" ? sleepPanel : pv.panel === "chapters" ? chaptersPanel
                             : pv.panel === "info" ? infoPanel : pv.panel === "cast" ? castPanel
                             : pv.panel === "subs" ? subsPanel : pv.panel === "tools" ? toolsPanel
                             : pv.panel === "picture" ? picturePanel : null
        }
        }
    }

    Component {
        id: tracksPanel
        // three columns side by side (a narrow window wraps them), a rule between them
        Flow {
            width: parent ? parent.width : 0
            spacing: 26
            // ------------------------------------------------ sound
            PanelColumn {
                id: ac
                width: 280
                spacing: 6
                PanelTitle { text: qsTr("Áudio"); width: parent.width }
                Item { width: 1; height: 4 }
                Repeater {
                    model: player.audioTracks
                    TrackItem { objectName: "atrack_" + index; text: modelData.name; selected: modelData.id === player.audioTrack; onClicked: player.setAudioTrack(modelData.id) }
                }
                Hint { visible: player.audioTracks.length === 0; text: qsTr("Nenhuma faixa") }
                Divider {}
                Caption { text: qsTr("Atraso do áudio") }
                Hint { text: qsTr("Se a fala vem antes ou depois da boca, corrija aqui.") }
                Stepper { value: player.audioDelay; onChanged: (v) => player.setAudioDelay(v) }
                Divider {}
                Caption { text: qsTr("Saída de áudio") }
                Dropdown {
                    objectName: "audioDevices"
                    itemPrefix: "adev_"
                    width: parent.width
                    maxWidth: parent.width
                    model: player.audioDevices.map(function (d) { return { value: d.id, text: d.name } })
                    value: player.audioDevice
                    onPicked: (v) => player.setAudioDevice(v)
                }
            }
            // ------------------------------------------------ subtitles
            PanelColumn {
                id: sc
                width: 300
                spacing: 6
                PanelTitle { text: qsTr("Legendas"); width: parent.width }
                Flow {
                    width: parent.width; spacing: 6
                    Chip { id: addSub; objectName: "addSubBtn"; icon: "file"; text: qsTr("Abrir arquivo"); onClicked: pv.loadSubtitle() }
                    Chip { id: findSub; objectName: "findSubBtn"; icon: "search"; visible: subsearch.available && player.currentPath !== ""; text: qsTr("Buscar online"); onClicked: { pv.panel = "subs"; subsearch.find(pv.subLanguages) } }
                }
                Item { width: 1; height: 2 }
                Repeater {
                    model: player.subtitleTracks
                    TrackItem { objectName: "strack_" + index; text: modelData.name; selected: modelData.id === player.subtitleTrack; onClicked: player.setSubtitleTrack(modelData.id) }
                }
                Hint { visible: player.subtitleTracks.length === 0; text: qsTr("Este vídeo não tem legendas. Abra um arquivo, busque online ou arraste um .srt para a janela.") }
                Divider {}
                Caption { text: qsTr("Sincronia") }
                Hint { text: qsTr("Legenda adiantada: +. Atrasada: −.") }
                Stepper { value: player.subtitleDelay; onChanged: (v) => player.setSubtitleDelay(v) }
                Divider {}
                Caption { text: qsTr("Aparência") }
                // one labelled line per choice: size, colour, background
                Repeater {
                    model: [
                        { label: qsTr("Tamanho"), key: "subSize", opts: [{ v: "small", t: qsTr("Pequena") }, { v: "normal", t: qsTr("Normal") }, { v: "large", t: qsTr("Grande") }, { v: "huge", t: qsTr("Enorme") }] },
                        { label: qsTr("Cor"), key: "subColor", opts: [{ v: "white", t: qsTr("Branca") }, { v: "yellow", t: qsTr("Amarela") }] },
                        { label: qsTr("Fundo"), key: "subBackground", opts: [{ v: "outline", t: qsTr("Contorno") }, { v: "box", t: qsTr("Fundo escuro") }] }
                    ]
                    Item {
                        id: styleLine
                        readonly property string key: modelData.key
                        width: sc.width
                        height: Math.max(34, appFlow.height)
                        Text { width: 70; y: 8; text: modelData.label; color: Qt.rgba(1, 1, 1, 0.7); font.pixelSize: 13; elide: Text.ElideRight }
                        Flow {
                            id: appFlow
                            x: 76; width: parent.width - 76; spacing: 6
                            Repeater {
                                model: modelData.opts
                                Chip {
                                    objectName: styleLine.key + "_" + modelData.v
                                    height: 32; text: modelData.t
                                    selected: player.subtitleStyle[styleLine.key] === modelData.v
                                    onClicked: player.setSubtitleStyle(styleLine.key, modelData.v)
                                }
                            }
                        }
                    }
                }
            }
            // ------------------------------------------------ more subtitles
            PanelColumn {
                id: mc
                width: 280
                spacing: 6
                visible: !player.isAudio
                PanelTitle { text: qsTr("Mais legendas"); width: parent.width }
                Item { width: 1; height: 4 }
                Caption { text: qsTr("Segunda legenda") }
                Hint {
                    text: tools.cuesName && tools.cuesName !== "ai" ? qsTr("No alto da tela: %1").arg(tools.cuesName)
                          : qsTr("Duas línguas ao mesmo tempo: esta aparece no alto da tela.")
                    color: tools.cuesName && tools.cuesName !== "ai" ? "white" : Qt.rgba(1, 1, 1, 0.64)
                }
                Row {
                    spacing: 6
                    Chip { objectName: "secondSubBtn"; icon: "file"; text: qsTr("Abrir arquivo"); onClicked: pv.loadSecondSubtitle() }
                    Chip { objectName: "secondSubClear"; icon: "close"; visible: tools.cuesName !== "" && tools.cuesName !== "ai"; text: qsTr("Remover"); onClicked: tools.clearSecondSubtitle() }
                }
                Divider {}
                Caption { text: qsTr("Legendas por IA") }
                ToggleLine {
                    toggleName: "aiSubsToggle"
                    enabled: aisubs.available
                    title: qsTr("Escrever a partir da fala")
                    desc: qsTr("Para vídeos sem legenda. Tudo no seu computador, sem enviar nada.")
                    checked: settings.aiSubs
                    onToggled: (on) => settings.aiSubs = on
                }
                ToggleLine {
                    toggleName: "aiTranslateToggle"
                    enabled: aisubs.available
                    title: qsTr("Traduzir para o inglês")
                    desc: qsTr("Usa um modelo maior (514 MB), baixado na primeira vez.")
                    checked: settings.aiSubsTranslate
                    onToggled: (on) => settings.aiSubsTranslate = on
                }
                StatusLine {
                    objectName: "aiSubsStatus"
                    text: !aisubs.available ? qsTr("Indisponível neste computador (precisa de uma placa de vídeo com Vulkan).")
                          : settings.aiSubs ? (aisubs.status + (aisubs.progress > 0 && aisubs.progress < 1 ? " " + Math.round(aisubs.progress * 100) + "%" : ""))
                          : ""
                    kind: !aisubs.available ? "paused" : settings.aiSubs && aisubs.progress >= 1 ? "on" : "idle"
                }
            }
        }
    }

    Component {
        id: toolsPanel
        // two columns: moving around the video (frames, bookmarks) | the folder and the clip
        Flow {
            width: parent ? parent.width : 0
            spacing: 26
            PanelColumn {
                id: tl1
                width: 340
                spacing: 6
                PanelTitle { text: qsTr("Ferramentas"); width: parent.width }
                Item { width: 1; height: 4 }
                Caption { text: qsTr("Quadro a quadro") }
                Hint { text: qsTr("Pausa e anda um quadro por vez, para achar o momento exato.") }
                Row {
                    spacing: 6
                    Chip { objectName: "frameBackBtn"; icon: "left"; text: qsTr("Anterior"); onClicked: player.frameBack() }
                    Chip { objectName: "frameStepBtn"; icon: "right"; text: qsTr("Próximo"); onClicked: player.frameStep() }
                }
                Hint { text: qsTr("Teclas: Shift+E volta, E avança."); color: Qt.rgba(1, 1, 1, 0.5); font.pixelSize: 12 }
                Divider {}
                Caption { text: qsTr("Favoritos") }
                Hint {
                    text: tools.bookmarks.length ? qsTr("Clique num horário para voltar a ele. Eles também aparecem na barra de tempo.")
                                                 : qsTr("Marque cenas deste vídeo para voltar a elas depois.")
                }
                Chip { objectName: "addBookmarkBtn"; icon: "add"; primary: true; text: qsTr("Favoritar este momento (B)"); onClicked: tools.addBookmark() }
                Flow {
                    width: parent.width; spacing: 6
                    visible: tools.bookmarks.length > 0
                    Repeater {
                        model: tools.bookmarks
                        Row {
                            spacing: 2
                            Chip { objectName: "bookmark_" + index; icon: "star"; text: U.time(modelData); onClicked: tools.jumpBookmark(modelData) }
                            Chip { objectName: "bookmarkDel_" + index; icon: "close"; text: ""; width: 38; onClicked: tools.removeBookmark(modelData) }
                        }
                    }
                }
            }
            PanelColumn {
                id: tl2
                width: 340
                spacing: 6
                Item { width: 1; height: tl2.x > 0 ? 34 : 0 }
                Caption { text: qsTr("Pular abertura e encerramento") }
                Hint { text: qsTr("Marque uma vez e vale para todos os vídeos desta pasta, como os episódios de uma série.") }
                StatusLine {
                    text: (tools.introEnd > 0 || tools.outroLength > 0)
                          ? qsTr("Nesta pasta: abertura até %1, encerramento nos últimos %2.").arg(tools.introEnd > 0 ? U.time(tools.introEnd) : "—").arg(tools.outroLength > 0 ? U.time(tools.outroLength) : "—")
                          : ""
                    kind: "on"
                }
                Flow {
                    width: parent.width; spacing: 6
                    Chip { objectName: "markIntroBtn"; text: qsTr("A abertura termina aqui"); onClicked: tools.markIntroEnd() }
                    Chip { objectName: "markOutroBtn"; text: qsTr("O encerramento começa aqui"); onClicked: tools.markOutroStart() }
                    Chip { objectName: "clearSkipBtn"; icon: "close"; visible: tools.introEnd > 0 || tools.outroLength > 0; text: qsTr("Limpar"); onClicked: tools.clearSkip() }
                }
                Divider {}
                Caption { text: qsTr("Salvar trecho") }
                Hint {
                    text: player.loopA >= 0 && player.loopB > player.loopA ? qsTr("O trecho A-B marcado (%1).").arg(U.time(player.loopB - player.loopA))
                          : qsTr("Salva os próximos 6 segundos. Para escolher o trecho, marque o início e o fim com a tecla L.")
                }
                Row {
                    spacing: 6
                    Chip { objectName: "saveClipBtn"; icon: "film"; enabled: tools.exporting === ""; text: tools.exporting === "mp4" ? qsTr("Salvando…") : qsTr("Vídeo (MP4)"); onClicked: tools.saveClip() }
                    Chip { objectName: "saveGifBtn"; icon: "picture"; enabled: tools.exporting === ""; text: tools.exporting === "gif" ? qsTr("Criando…") : qsTr("GIF animado"); onClicked: tools.saveGif() }
                }
            }
        }
    }

    Component {
        id: speedPanel
        Column {
            spacing: 18
            Row {
                width: parent.width
                PanelTitle { text: qsTr("Velocidade"); width: parent.width - big.width }
                Text { id: big; text: player.rate.toFixed(2) + "×"; color: theme.accent; font.family: theme.displayFont; font.pixelSize: 28; font.weight: Font.Bold }
            }
            Flow {
                width: parent.width
                spacing: 8
                Repeater {
                    model: [0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 3.0]
                    Chip { objectName: "speed_" + modelData; text: modelData + "×"; selected: Math.abs(player.rate - modelData) < 0.001; onClicked: player.rate = modelData }
                }
            }
            MiniSlider { width: parent.width; from: 0.25; to: 4; stepSize: 0.05; value: player.rate; onMedia: true; onMoved: (v) => player.rate = v }
        }
    }

    Component {
        id: eqPanel
        Column {
            spacing: 18
            Row {
                width: parent.width
                PanelTitle { text: bottom.compact ? "" : qsTr("Equalizador"); width: parent.width - eqSw.width }
                Toggle { id: eqSw; objectName: "eqToggle"; checked: player.eqEnabled; onToggled: (on) => player.setEqEnabled(on) }
            }
            Row {
                width: parent.width
                spacing: 12
                Toggle { id: normSw; objectName: "normalizeToggle"; anchors.verticalCenter: parent.verticalCenter; checked: player.normalize; onToggled: (on) => player.setNormalize(on) }
                Column {
                    anchors.verticalCenter: parent.verticalCenter
                    width: parent.width - normSw.width - 12
                    Text { text: qsTr("Normalizar volume"); color: "white"; font.pixelSize: 14; font.weight: Font.DemiBold }
                    Text { width: parent.width; wrapMode: Text.WordWrap; text: qsTr("Equilibra diálogos baixos e explosões altas."); color: Qt.rgba(1, 1, 1, 0.6); font.pixelSize: 12 }
                }
            }
            Flow {
                width: parent.width
                spacing: 6
                Repeater {
                    model: player.eqPresets
                    Chip { objectName: "eqp_" + index; text: qsTr(modelData); selected: index === player.eqPreset; height: 32; onClicked: player.setEqPreset(index) }
                }
            }
            Row {
                spacing: 0
                opacity: player.eqEnabled ? 1 : 0.4
                Column {
                    width: 56; spacing: 8
                    MiniSlider { vertical: true; height: 150; anchors.horizontalCenter: parent.horizontalCenter; from: -20; to: 20; center: 0; value: player.eqPreamp; onMedia: true; accent: "white"; onMoved: (v) => player.setEqPreamp(v) }
                    Text { anchors.horizontalCenter: parent.horizontalCenter; text: qsTr("Pré"); color: Qt.rgba(1, 1, 1, 0.6); font.pixelSize: 11 }
                }
                Repeater {
                    model: player.eqFrequencies
                    Column {
                        width: 52; spacing: 8
                        MiniSlider { objectName: "eqband_" + index; vertical: true; height: 150; anchors.horizontalCenter: parent.horizontalCenter; from: -20; to: 20; center: 0; value: player.eqBands[index]; onMedia: true; onMoved: (v) => player.setEqBand(index, v) }
                        Text { anchors.horizontalCenter: parent.horizontalCenter; text: modelData; color: Qt.rgba(1, 1, 1, 0.6); font.pixelSize: 11 }
                    }
                }
            }
        }
    }

    component PicToggle: Rectangle {
        id: tg
        property bool on: false
        signal toggled(bool on)
        width: 24; height: 24; radius: 6
        color: on ? theme.accent : "transparent"
        border.width: on ? 0 : 2; border.color: Qt.rgba(1, 1, 1, 0.35)
        Behavior on color { ColorAnimation { duration: 120 } }
        Icon { anchors.centerIn: parent; name: "check"; size: 13; color: "white"; visible: tg.on }
        MouseArea { anchors.fill: parent; anchors.margins: -6; cursorShape: Qt.PointingHandCursor; onClicked: tg.toggled(!tg.on) }
    }
    // one effect: switch, name, strength slider, value (Splash's Picture² rows)
    component BoostRow: Item {
        id: br
        property string label: ""
        property int value: 0
        property string objName: ""
        signal toggled(bool on)
        signal moved(int v)
        width: parent ? parent.width : 400; height: 40
        PicToggle { anchors.verticalCenter: parent.verticalCenter; on: br.value > 0; onToggled: (on) => br.toggled(on) }
        Text { x: 38; width: 150; anchors.verticalCenter: parent.verticalCenter; text: br.label; color: br.value > 0 ? "white" : Qt.rgba(1, 1, 1, 0.7); font.pixelSize: 15; font.weight: br.value > 0 ? Font.DemiBold : Font.Normal; elide: Text.ElideRight }
        MiniSlider {
            objectName: br.objName
            x: 196; width: parent.width - 196 - 52; anchors.verticalCenter: parent.verticalCenter
            from: 0; to: 100; stepSize: 1; value: br.value; onMedia: true
            onMoved: (v) => br.moved(Math.round(v))
        }
        Text {
            anchors.right: parent.right; width: 44; anchors.verticalCenter: parent.verticalCenter
            horizontalAlignment: Text.AlignRight; text: br.value
            color: br.value > 0 ? theme.accent : Qt.rgba(1, 1, 1, 0.45)
            font.pixelSize: 14; font.weight: Font.DemiBold; font.features: { "tnum": 1 }
        }
    }

    Component {
        id: picturePanel
        Column {
            spacing: 8
            Item {
                width: parent.width; height: 34
                PanelTitle { anchors.verticalCenter: parent.verticalCenter; text: qsTr("Movimento e realces"); width: parent.width - prow.width - 12 }
                Row {
                    id: prow
                    anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                    spacing: 6
                    Chip { objectName: "presetSave"; height: 32; icon: "add"; text: qsTr("Salvar"); onClicked: pv.saveUserPreset() }
                    Chip {
                        objectName: "presetRemove"; height: 32; icon: "delete"
                        enabled: pv.presetIndex >= pv.builtinPresets.length
                        onClicked: pv.removeUserPreset(pv.presetIndex)
                    }
                }
            }
            Caption { text: qsTr("Predefinição") }
            Flow {
                width: parent.width; spacing: 6
                Repeater {
                    model: pv.allPresets
                    Chip { objectName: "preset_" + index; height: 32; text: modelData.name; selected: pv.presetIndex === index; onClicked: pv.applyPreset(index) }
                }
            }
            Divider {}
            // smooth motion: switch + how many pictures a second
            Item {
                width: parent.width; height: 40
                PicToggle { anchors.verticalCenter: parent.verticalCenter; on: settings.smoothMotion !== "off"; onToggled: (on) => pv.setMotionOn(on) }
                Text { x: 38; anchors.verticalCenter: parent.verticalCenter; text: qsTr("Movimento suave"); color: settings.smoothMotion !== "off" ? "white" : Qt.rgba(1, 1, 1, 0.7); font.pixelSize: 15; font.weight: settings.smoothMotion !== "off" ? Font.DemiBold : Font.Normal }
                Segmented {
                    objectName: "pictureMotionSeg"
                    anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                    onMedia: true
                    opacity: settings.smoothMotion !== "off" ? 1 : 0.5
                    options: [{ text: "2x", value: "2x" }, { text: "60", value: "60" }, { text: "120", value: "120" }, { text: qsTr("Tela"), value: "max" }]
                    value: settings.smoothMotion
                    onPicked: (v) => { settings.smoothMotion = v; settings.setValue("smoothMotionLast", v) }
                }
            }
            StatusLine {
                visible: settings.smoothMotion !== "off"
                text: pv.pictureStatus.motion === "on" ? qsTr("%1 → %2 quadros por segundo.").arg(Math.round(pv.pictureStatus.motionFrom)).arg(Math.round(pv.pictureStatus.motionTo))
                      : pv.pictureStatus.motion === "ready" ? qsTr("Começa quando o vídeo tocar.")
                      : qsTr("Sem efeito neste vídeo: ele já é rápido o bastante para a tela.")
                kind: pv.pictureStatus.motion === "on" ? "on" : "idle"
            }
            BoostRow {
                objName: "pictureDetail"; label: qsTr("Realce de detalhes"); value: settings.detailBoost
                onToggled: (on) => pv.setDetailOn(on)
                onMoved: (v) => { settings.detailBoost = v; if (v > 0) settings.setValue("detailBoostLast", v) }
            }
            BoostRow {
                objName: "pictureLight"; label: qsTr("Realce de luz"); value: settings.lightBoost
                onToggled: (on) => pv.setLightOn(on)
                onMoved: (v) => { settings.lightBoost = v; if (v > 0) settings.setValue("lightBoostLast", v) }
            }
            Divider {}
            Hint {
                text: qsTr("G abre este painel · V liga/desliga o movimento suave · Shift+V troca a predefinição.")
                color: Qt.rgba(1, 1, 1, 0.5); font.pixelSize: 12
            }
        }
    }

    Component {
        id: adjustPanel
        // colour and light | the frame (fit, rotation, aspect, zoom) | what is processing the picture
        Flow {
            width: parent ? parent.width : 0
            spacing: 26
            PanelColumn {
                id: aj1
                width: 400
                spacing: 6
                Item {
                    width: parent.width; height: rs.height
                    PanelTitle { anchors.verticalCenter: parent.verticalCenter; text: qsTr("Imagem"); width: parent.width - rs.width - 12 }
                    Chip { id: rs; objectName: "adjReset"; anchors.right: parent.right; icon: "refresh"; text: qsTr("Restaurar"); onClicked: { player.resetAdjust(); pv.resetGeometry() } }
                }
                Item { width: 1; height: 4 }
                Caption { text: qsTr("Cor e brilho") }
                Repeater {
                    model: [
                        { key: "brightness", label: qsTr("Brilho"), from: 0, to: 2, center: 1 },
                        { key: "contrast", label: qsTr("Contraste"), from: 0, to: 2, center: 1 },
                        { key: "saturation", label: qsTr("Saturação"), from: 0, to: 3, center: 1 },
                        { key: "gamma", label: qsTr("Gama"), from: 0.1, to: 3, center: 1 },
                        { key: "hue", label: qsTr("Matiz"), from: -180, to: 180, center: 0 },
                    ]
                    Item {
                        width: aj1.width; height: 36
                        readonly property real v: player.adjust[modelData.key]
                        readonly property bool changed: Math.abs(v - modelData.center) > 0.005
                        Text { width: 96; anchors.verticalCenter: parent.verticalCenter; text: modelData.label; color: parent.changed ? "white" : Qt.rgba(1, 1, 1, 0.8); font.pixelSize: 14; font.weight: parent.changed ? Font.DemiBold : Font.Normal; elide: Text.ElideRight }
                        MiniSlider {
                            objectName: "adj_" + modelData.key
                            x: 104; width: parent.width - 104 - 64; anchors.verticalCenter: parent.verticalCenter
                            from: modelData.from; to: modelData.to; center: modelData.center
                            value: parent.v; onMedia: true
                            onMoved: (v) => player.setAdjust(modelData.key, v)
                        }
                        // as people read it: 100% is the picture as it came, hue in degrees
                        Text {
                            anchors.right: parent.right; width: 56; anchors.verticalCenter: parent.verticalCenter
                            horizontalAlignment: Text.AlignRight
                            text: modelData.key === "hue" ? Math.round(parent.v) + "°" : Math.round(parent.v * 100) + "%"
                            color: parent.changed ? theme.accent : Qt.rgba(1, 1, 1, 0.55)
                            font.pixelSize: 13; font.weight: Font.DemiBold; font.features: { "tnum": 1 }
                        }
                    }
                }
                Divider {}
                Caption { text: qsTr("Processamento neste vídeo") }
                // real HDR, where the screen is in HDR now (the same switch as Settings › Imagem)
                Item {
                    width: parent.width; height: 36
                    visible: typeof hdrout !== "undefined" && hdrout.screenInfo.hdr === true
                    Text { anchors.verticalCenter: parent.verticalCenter; width: parent.width - 64; elide: Text.ElideRight; text: qsTr("HDR real em telas HDR"); color: "white"; font.pixelSize: 14 }
                    Toggle { objectName: "adjHdrToggle"; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter; checked: settings.hdrOutput !== "off"; onToggled: (on) => settings.hdrOutput = on ? "auto" : "off" }
                }
                // the same words as Settings › Imagem: what is on, what is paused and why
                StatusLine {
                    text: pv.pictureStatus.hdr > 0 ? (pv.pictureStatus.hdrOut
                              ? qsTr("HDR real: branco em %1 nits, realces até %2.").arg(Math.round(pv.pictureStatus.outWhite)).arg(Math.round(pv.pictureStatus.outPeak))
                              : qsTr("HDR convertido para a tela comum."))
                          : qsTr("Vídeo comum (SDR).")
                    kind: pv.pictureStatus.hdr > 0 && pv.pictureStatus.hdrOut ? "on" : "idle"
                }
                StatusLine {
                    visible: settings.smoothMotion !== "off"
                    text: pv.pictureStatus.motion === "on" ? qsTr("Movimento suave: %1 → %2 quadros por segundo.").arg(Math.round(pv.pictureStatus.motionFrom)).arg(Math.round(pv.pictureStatus.motionTo))
                          : pv.pictureStatus.motion === "ready" ? qsTr("Movimento suave: começa quando o vídeo tocar.")
                          : qsTr("Movimento suave: sem efeito neste vídeo (ele já é rápido o bastante para a tela).")
                    kind: pv.pictureStatus.motion === "on" ? "on" : "idle"
                }
                StatusLine {
                    visible: appctl.nvidiaRtx && (settings.rtxVsr || settings.rtxHdr)
                    text: "RTX Video: " + U.rtxLine(true, true, pv.pictureStatus.rtx)[0]
                    kind: U.rtxLine(true, true, pv.pictureStatus.rtx)[1]
                }
                StatusLine {
                    visible: settings.lightBoost > 0 || settings.detailBoost > 0
                    text: qsTr("Realce de luz %1% · de detalhes %2%").arg(settings.lightBoost).arg(settings.detailBoost)
                    kind: "on"
                }
                Chip { objectName: "adjOpenPicture"; height: 32; icon: "picture"; text: qsTr("Ajustar movimento e realces (G)"); onClicked: pv.panel = "picture" }
            }
            PanelColumn {
                id: aj2
                width: 320
                spacing: 6
                Item { width: 1; height: aj2.x > 0 ? 34 : 0 }
                Caption { text: qsTr("Enquadramento") }
                Segmented {
                    onMedia: true
                    options: [{ text: qsTr("Ajustar"), value: VideoOutput.PreserveAspectFit }, { text: qsTr("Preencher"), value: VideoOutput.PreserveAspectCrop }, { text: qsTr("Esticar"), value: VideoOutput.Stretch }]
                    value: pv.fillMode
                    onPicked: (v) => pv.fillMode = v
                }
                Divider {}
                Caption { text: qsTr("Girar e espelhar") }
                Flow {
                    width: parent.width; spacing: 6
                    Chip { objectName: "rotateLeft"; height: 32; icon: "rotate"; text: "−90°"; onClicked: pv.rotate(-90) }
                    Chip { objectName: "rotateRight"; height: 32; icon: "rotate"; text: "+90°"; onClicked: pv.rotate(90) }
                    Chip { objectName: "mirror"; height: 32; text: qsTr("Espelhar"); selected: pv.videoMirror; onClicked: pv.videoMirror = !pv.videoMirror }
                }
                Divider {}
                Caption { text: qsTr("Proporção") }
                Flow {
                    width: parent.width; spacing: 6
                    Repeater {
                        model: [{ v: "", t: qsTr("Original") }, { v: "16:9", t: "16:9" }, { v: "4:3", t: "4:3" }, { v: "21:9", t: "21:9" }, { v: "1:1", t: "1:1" }]
                        Chip { objectName: "aspect_" + (modelData.v || "auto"); height: 32; text: modelData.t; selected: pv.videoAspect === modelData.v; onClicked: pv.videoAspect = modelData.v }
                    }
                }
                Divider {}
                Caption { text: qsTr("Zoom") }
                Flow {
                    width: parent.width; spacing: 6
                    Repeater {
                        model: [1, 1.25, 1.5, 2]
                        Chip { objectName: "zoom_" + modelData; height: 32; text: Math.round(modelData * 100) + "%"; selected: Math.abs(pv.videoZoom - modelData) < 0.01; onClicked: pv.videoZoom = modelData }
                    }
                }
                Divider {}
                Caption { text: qsTr("Desentrelaçar") }
                Hint { text: qsTr("Para gravações de TV com linhas tremidas."); color: Qt.rgba(1, 1, 1, 0.5); font.pixelSize: 12 }
                Segmented {
                    onMedia: true
                    options: [{ text: qsTr("Automático"), value: "auto" }, { text: qsTr("Ligado"), value: "on" }, { text: qsTr("Desligado"), value: "off" }]
                    value: player.deinterlace
                    onPicked: (v) => player.setDeinterlace(v)
                }
            }
        }
    }

    Component {
        id: chaptersPanel
        Column {
            spacing: 6
            PanelTitle { text: qsTr("Capítulos") }
            Item { width: 1; height: 6 }
            ListView {
                width: parent.width
                height: Math.min(contentHeight, 42 * 8)
                clip: true
                boundsBehavior: Flickable.StopAtBounds
                model: player.chapters
                delegate: TrackItem {
                    objectName: "chapter_" + index
                    width: ListView.view.width
                    text: U.time(modelData.time) + "    " + modelData.name
                    selected: index === player.chapter
                    onClicked: player.setChapter(index)
                }
            }
        }
    }

    Component {
        id: infoPanel
        Column {
            id: ip
            spacing: 10
            property var info: player.mediaInfo()
            Timer { interval: 1000; running: true; repeat: true; onTriggered: ip.info = player.mediaInfo() }
            function size(b) { return b >= 1073741824 ? (b / 1073741824).toFixed(2) + " GB" : (b / 1048576).toFixed(1) + " MB" }
            readonly property var lines: {
                var i = ip.info, out = []
                out.push([qsTr("Arquivo"), i.path ? i.path.split(/[\\/]/).pop() : "—"])
                if (i.container) out.push([qsTr("Formato"), i.container + (i.size ? "  ·  " + ip.size(i.size) : "")])
                if (i.length > 0) out.push([qsTr("Duração"), U.time(i.length) + (i.bitrate ? "  ·  " + i.bitrate + " kbit/s" : "")])
                for (var k = 0; k < i.tracks.length; k++) {
                    var t = i.tracks[k]
                    if (t.type === "video")
                        out.push([qsTr("Vídeo"), t.codec.toUpperCase() + "  ·  " + t.width + " × " + t.height + (t.fps ? "  ·  " + t.fps.toFixed(t.fps % 1 ? 2 : 0) + " fps" : "")])
                    else if (t.type === "audio")
                        out.push([qsTr("Áudio"), t.codec.toUpperCase() + "  ·  " + qsTr("%n canal(is)", "", t.channels) + "  ·  " + (t.rate / 1000) + " kHz" + (t.language ? "  ·  " + t.language : "")])
                    else if (t.type === "text")
                        out.push([qsTr("Legenda"), t.codec.toUpperCase() + (t.language ? "  ·  " + t.language : "")])
                }
                if (i.videoSize) out.push([qsTr("Na tela"), i.videoSize + "  ·  " + qsTr("%1 quadros, %2 descartados").arg(i.displayed).arg(i.dropped)])
                return out
            }
            Row {
                width: parent.width
                PanelTitle { text: qsTr("Informações da mídia"); width: parent.width - cp.width }
                Chip {
                    id: cp; objectName: "infoCopy"; text: qsTr("Copiar")
                    onClicked: {
                        var s = []
                        for (var j = 0; j < ip.lines.length; j++) s.push(ip.lines[j][0] + ": " + ip.lines[j][1])
                        appctl.copyText(s.join("\n"))
                    }
                }
            }
            Item { width: 1; height: 4 }
            Repeater {
                model: ip.lines
                Row {
                    width: ip.width
                    spacing: 12
                    Text { width: 110; text: modelData[0]; color: Qt.rgba(1, 1, 1, 0.55); font.pixelSize: 13; elide: Text.ElideRight }
                    Text { width: parent.width - 122; text: modelData[1]; color: "white"; font.pixelSize: 13; wrapMode: Text.Wrap; font.features: { "tnum": 1 } }
                }
            }
        }
    }

    Component {
        id: castPanel
        Column {
            spacing: 6
            PanelTitle { text: qsTr("Transmitir") }
            Text { width: parent.width; wrapMode: Text.WordWrap; text: qsTr("Aparelhos Chromecast na mesma rede Wi-Fi aparecem aqui."); color: Qt.rgba(1, 1, 1, 0.6); font.pixelSize: 13 }
            Item { width: 1; height: 6 }
            TrackItem { objectName: "castLocal"; text: qsTr("Este computador"); selected: player.castingTo === ""; onClicked: player.setRenderer(-1) }
            Repeater {
                model: player.renderers
                TrackItem { objectName: "cast_" + index; text: modelData.name; selected: player.castingTo === modelData.name; onClicked: player.setRenderer(index) }
            }
            Row {
                visible: player.renderers.length === 0
                spacing: 10
                leftPadding: 12; topPadding: 6
                Item {
                    width: 14; height: 14
                    anchors.verticalCenter: parent.verticalCenter
                    RotationAnimation on rotation { from: 0; to: 360; duration: 900; loops: Animation.Infinite; running: pv.panel === "cast" }
                    Rectangle { width: 5; height: 5; radius: 2.5; color: theme.accent; x: 4.5 }
                }
                Text { text: qsTr("Procurando aparelhos na rede…"); color: Qt.rgba(1, 1, 1, 0.7); font.pixelSize: 13 }
            }
        }
    }

    Component {
        id: subsPanel
        Column {
            spacing: 8
            Row {
                width: parent.width
                PanelTitle { text: qsTr("Legendas online"); width: parent.width - back.width }
                Chip { id: back; text: qsTr("Voltar"); onClicked: pv.panel = "tracks" }
            }
            Text { width: parent.width; wrapMode: Text.WordWrap; text: qsTr("Do OpenSubtitles.com. As marcadas com ✓ foram feitas para este arquivo."); color: Qt.rgba(1, 1, 1, 0.6); font.pixelSize: 13 }
            Text {
                visible: subsearch.status !== ""
                width: parent.width; wrapMode: Text.WordWrap
                text: subsearch.status; color: "white"; font.pixelSize: 14; topPadding: 6
            }
            ListView {
                objectName: "subResults"
                width: parent.width
                height: Math.min(contentHeight, 42 * 7)
                clip: true
                boundsBehavior: Flickable.StopAtBounds
                model: subsearch.results
                delegate: TrackItem {
                    objectName: "subResult_" + index
                    width: ListView.view.width
                    text: (modelData.exact ? "✓  " : "") + modelData.language.toUpperCase() + "   " + modelData.name
                    onClicked: subsearch.fetch(index)
                }
            }
        }
    }

    Component {
        id: sleepPanel
        Column {
            spacing: 16
            PanelTitle { text: qsTr("Timer de sono") }
            Text { width: parent.width; wrapMode: Text.WordWrap; text: player.sleepMinutes > 0 ? qsTr("Pausando em %1 min.").arg(player.sleepMinutes) : qsTr("Pausa a reprodução automaticamente."); color: Qt.rgba(1, 1, 1, 0.7); font.pixelSize: 14 }
            Flow {
                width: parent.width; spacing: 8
                Repeater {
                    model: [15, 30, 45, 60, 90, 120]
                    Chip { objectName: "sleep_" + modelData; text: qsTr("%1 min").arg(modelData); onClicked: player.setSleepTimer(modelData) }
                }
                Chip { objectName: "sleepOff"; text: qsTr("Desligar"); selected: player.sleepMinutes === 0; onClicked: player.setSleepTimer(0) }
            }
        }
    }

    // ------------------------------------------------------ up next side panel
    GlassPanel {
        id: queuePanel
        objectName: "queuePanel"
        width: Math.min(400, pv.width * 0.3)
        anchors.top: parent.top; anchors.topMargin: 100
        anchors.bottom: parent.bottom
        anchors.bottomMargin: player.isAudio ? musicStage.dockBottom + musicStage.dockH + 16 : 36
        x: pv.queueOpen && pv.controlsVisible ? pv.width - width - 32 : pv.width + 20
        Behavior on x { NumberAnimation { duration: 320; easing.type: Easing.OutCubic } }
        visible: x < pv.width
        onXChanged: remap()
        radius: 32
        backdrop: backdrop
        geometryTick: pv.glassTick
        tint: Qt.rgba(0.07, 0.07, 0.09, 0.6)
        MouseArea { anchors.fill: parent; hoverEnabled: true; onPositionChanged: pv.poke(); onWheel: (w) => { w.accepted = true; pv.poke() } }

        Text { x: 24; y: 24; text: qsTr("A seguir"); color: "white"; font.family: theme.displayFont; font.pixelSize: 26; font.weight: Font.DemiBold }
        Text { anchors.right: parent.right; anchors.rightMargin: 24; y: 34; text: qsTr("%n item(ns)", "", player.queueCount); color: Qt.rgba(1, 1, 1, 0.55); font.pixelSize: 13 }
        ListView {
            id: ql
            anchors.fill: parent
            anchors.topMargin: 72; anchors.margins: 12
            clip: true
            spacing: 4
            model: player.queueModel
            currentIndex: player.currentIndex
            delegate: Rectangle {
                objectName: "qitem_" + index
                width: ql.width; height: 72; radius: 18
                readonly property bool cur: index === player.currentIndex
                readonly property var info: { library.revision; return library.info(modelData.path) }
                color: cur ? Qt.rgba(1, 1, 1, 0.14) : (qm.containsMouse ? Qt.rgba(1, 1, 1, 0.07) : "transparent")
                Rectangle {
                    id: qth
                    x: 10; anchors.verticalCenter: parent.verticalCenter
                    width: modelData.audio ? 52 : 92; height: 52; radius: 12
                    color: Qt.rgba(1, 1, 1, 0.08)
                    Icon { anchors.centerIn: parent; name: modelData.audio ? "music" : "film"; size: 16; color: Qt.rgba(1, 1, 1, 0.4); visible: qi.status !== Image.Ready }
                    RoundedImage { id: qi; anchors.fill: parent; radius: 12; source: parent.parent.info.thumb || ""; sourceWidth: 200 }
                }
                Column {
                    anchors.left: qth.right; anchors.leftMargin: 14
                    anchors.right: parent.right; anchors.rightMargin: 14
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 3
                    Text { width: parent.width; elide: Text.ElideRight; text: parent.parent.info.title || modelData.title; color: parent.parent.cur ? theme.accent : "white"; font.pixelSize: 14; font.weight: Font.DemiBold }
                    Text { width: parent.width; elide: Text.ElideRight; text: parent.parent.cur ? (player.playing ? qsTr("Reproduzindo") : qsTr("Pausado")) : (parent.parent.info.duration ? U.time(parent.parent.info.duration) : ""); color: Qt.rgba(1, 1, 1, 0.55); font.pixelSize: 12 }
                }
                MouseArea { id: qm; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: player.playAt(index) }
            }
        }
    }
}
