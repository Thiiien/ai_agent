package vn.aegis.aegis_companion

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.widget.RemoteViews

class AegisQuickAssistWidgetProvider : AppWidgetProvider() {
    companion object {
        const val QUICK_ASSIST_URI = "aegis://assist?mode=voice"
        private const val REQ_WIDGET_ASSIST = 4105
    }

    override fun onUpdate(
        context: Context,
        appWidgetManager: AppWidgetManager,
        appWidgetIds: IntArray
    ) {
        val assistIntent = Intent(Intent.ACTION_VIEW, Uri.parse(QUICK_ASSIST_URI)).apply {
            setPackage(context.packageName)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        }
        val pendingIntent = PendingIntent.getActivity(
            context,
            REQ_WIDGET_ASSIST,
            assistIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        for (appWidgetId in appWidgetIds) {
            val views = RemoteViews(context.packageName, R.layout.aegis_quick_assist_widget).apply {
                setOnClickPendingIntent(R.id.aegis_widget_root, pendingIntent)
            }
            appWidgetManager.updateAppWidget(appWidgetId, views)
        }
    }
}
