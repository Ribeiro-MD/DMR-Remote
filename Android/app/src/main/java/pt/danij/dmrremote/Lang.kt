package pt.danij.dmrremote

import android.content.Context
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue

/** Idioma da app: inglês por defeito, português se for escolhido nas definições. */
object Lang {
    var code by mutableStateOf("en")
        private set

    fun load(context: Context) {
        code = prefs(context).getString("lang", "en")!!
    }

    fun set(context: Context, value: String) {
        code = value
        prefs(context).edit().putString("lang", value).apply()
    }

    private fun prefs(context: Context) = context.getSharedPreferences("ui", Context.MODE_PRIVATE)
}

fun tr(en: String, pt: String) = if (Lang.code == "pt") pt else en
