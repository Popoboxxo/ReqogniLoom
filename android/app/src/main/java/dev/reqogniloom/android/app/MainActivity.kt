package dev.reqogniloom.android.app

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import dev.reqogniloom.android.app.ui.AppNavHost
import dev.reqogniloom.android.app.ui.ReqogniLoomTheme

class MainActivity : ComponentActivity() {

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val container = (application as ReqogniLoomApp).container

        setContent {
            ReqogniLoomTheme {
                AppNavHost(container)
            }
        }
    }
}
