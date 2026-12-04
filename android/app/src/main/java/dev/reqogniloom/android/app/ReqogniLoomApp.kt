package dev.reqogniloom.android.app

import android.app.Application
import dev.reqogniloom.android.core.queue.QueueRuntime
import dev.reqogniloom.android.feature.car.CarDependencies

class ReqogniLoomApp : Application() {

    lateinit var container: AppContainer
        private set

    override fun onCreate() {
        super.onCreate()
        container = AppContainer(this)

        // A provider, not an instance: opening the SQLCipher database here would
        // block the main thread on every cold start.
        QueueRuntime.install(provider = { container.queueEngine })

        CarDependencies.install(
            capture = container.carCaptureGateway,
            interview = container.carInterviewGateway,
            voice = container.carVoiceInput,
        )
        CarDependencies.installRestrictions(
            dev.reqogniloom.android.feature.car.CarRestrictionsFactory.create(this),
        )

        container.scheduleSync()
    }
}
