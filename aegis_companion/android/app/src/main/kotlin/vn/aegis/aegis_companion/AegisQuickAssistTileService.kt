package vn.aegis.aegis_companion

import android.app.PendingIntent
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.service.quicksettings.Tile
import android.service.quicksettings.TileService

class AegisQuickAssistTileService : TileService() {
    companion object {
        const val QUICK_ASSIST_URI = "aegis://assist?mode=voice"
        private const val REQ_QS_ASSIST = 4100
    }

    override fun onStartListening() {
        super.onStartListening()
        qsTile?.apply {
            state = Tile.STATE_INACTIVE
            label = "Aegis Voice"
            updateTile()
        }
    }

    override fun onClick() {
        super.onClick()
        val assistIntent = Intent(Intent.ACTION_VIEW, Uri.parse(QUICK_ASSIST_URI)).apply {
            setPackage(packageName)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            val pending = PendingIntent.getActivity(
                this,
                REQ_QS_ASSIST,
                assistIntent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
            )
            startActivityAndCollapse(pending)
        } else {
            @Suppress("DEPRECATION")
            startActivityAndCollapse(assistIntent)
        }
    }
}
