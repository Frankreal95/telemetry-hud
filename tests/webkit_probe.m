// Exercise the local MCP app in the system WebKit renderer without a running window server.
#import <Cocoa/Cocoa.h>
#import <WebKit/WebKit.h>
#import <UniformTypeIdentifiers/UniformTypeIdentifiers.h>
#import <objc/runtime.h>

// Headless macOS sandboxes can lack the LaunchServices MIME registry. Supply the two
// standard identifiers in that process only. WebKit and ImageIO still encode the pixels.
static void configureRasterTypes(void) {
    if ([[UTType typeWithMIMEType:@"image/png"] isEqual:UTTypePNG]) return;
    SEL selector = @selector(typeWithMIMEType:);
    Method method = class_getClassMethod(UTType.class, selector);
    id (*lookup)(id, SEL, NSString *) = (void *)method_getImplementation(method);
    method_setImplementation(method, imp_implementationWithBlock(^UTType *(id receiver, NSString *mime) {
        if ([mime isEqualToString:@"image/png"]) return UTTypePNG;
        if ([mime isEqualToString:@"image/jpeg"]) return UTTypeJPEG;
        return lookup(receiver, selector, mime);
    }));
}

int main(int argc, char **argv) {
    @autoreleasepool {
        configureRasterTypes();
        [NSApplication sharedApplication];
        NSString *file = [NSString stringWithUTF8String:argv[1]];
        WebView *view = [[WebView alloc] initWithFrame:NSMakeRect(0, 0, atoi(argv[2]), 850)
                                             frameName:nil groupName:nil];
        NSString *html = [NSString stringWithContentsOfFile:file encoding:NSUTF8StringEncoding error:nil];
        [[view mainFrame] loadHTMLString:html baseURL:[NSURL fileURLWithPath:file]];
        NSDate *deadline = [NSDate dateWithTimeIntervalSinceNow:10];
        while ([deadline timeIntervalSinceNow] > 0) {
            [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:.025]];
            NSString *result = [view stringByEvaluatingJavaScriptFromString:@"window.testResult || ''"];
            if (result.length) {
                puts(result.UTF8String);
                return 0;
            }
        }
    }
    return 1;
}
