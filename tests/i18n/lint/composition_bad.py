from avui.i18n import translate  # marker seam used by the I1 migration batches

# forbidden: two translated fragments concatenated into one sentence
greeting = translate("app.greeting") + translate("app.punctuation")

# forbidden: translated fragment glued to string literals
farewell = "Goodbye, " + translate("app.username") + "!"

# forbidden: f-string assembling two translated fragments
summary = f"{translate('app.count')} {translate('app.items')} chosen"
