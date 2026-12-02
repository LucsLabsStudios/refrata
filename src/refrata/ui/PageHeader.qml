import QtQuick

// Big-text page header (One UI style).
Item {
    id: root
    property string eyebrow: ""
    property string title: ""
    property string subtitle: ""
    default property alias trailing: trail.data
    height: col.height
    Column {
        id: col
        width: parent.width - trail.width - 24
        spacing: 6
        Text {
            visible: root.eyebrow !== ""
            text: root.eyebrow.toUpperCase()
            color: theme.accent
            font.pixelSize: 12; font.weight: Font.Bold; font.letterSpacing: 2.2
        }
        // the title takes what the buttons on the right leave, and gets smaller rather than run under
        // them (a long word in a long language on a narrow window)
        Text {
            width: col.width
            text: root.title
            color: theme.text
            font.family: theme.displayFont
            fontSizeMode: Text.HorizontalFit
            minimumPixelSize: 34
            elide: Text.ElideRight
            font.pixelSize: 68
            font.weight: Font.DemiBold
            font.letterSpacing: -2
        }
        Text {
            visible: root.subtitle !== ""
            width: col.width
            text: root.subtitle
            color: theme.textDim
            wrapMode: Text.WordWrap; maximumLineCount: 2; elide: Text.ElideRight
            font.pixelSize: 16
        }
    }
    Row {
        id: trail
        anchors.right: parent.right
        anchors.bottom: col.bottom
        anchors.bottomMargin: 4
        spacing: 10
    }
}
