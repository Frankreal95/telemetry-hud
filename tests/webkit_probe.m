// Exercise the local MCP app in the system WebKit renderer without a running window server.
#import <Cocoa/Cocoa.h>
#import <WebKit/WebKit.h>

int main(int argc, char **argv) {
    @autoreleasepool {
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
